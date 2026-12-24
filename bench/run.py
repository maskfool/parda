"""How much private info gets through, how much harmless text is hidden, and how fast is it?

    python -m bench.run                                        read the test texts with Parda's AI and print the report
    python -m bench.run read test parda-ai tracer meridian     run models on the texts and keep their raw guesses
    python -m bench.run score dev                              compare all kept guesses at every limit, for tuning
    python -m bench.run report test                            measure Parda as a whole, as in bench/results.md

Parda's own models are downloaded if needed. The others need their own packages, so "read" can run in different environments;
what they found in the test texts is kept in bench/guesses. "dev" is for tuning. "test" is only for the final numbers.
"""
import json
import os
import re
import sys
import time
from pathlib import Path

from bench import data
from parda.vault import Vault

MODELS = Path(os.environ.get("PARDA_MODELS", "models"))
GUESSES = Path(os.environ.get("PARDA_GUESSES", Path(__file__).with_name("guesses")))
LETTER = r"(?:\w|['’]|[\u0900-\u097f])"  # a letter, digit or apostrophe; \w alone leaves out the vowel signs of Hindi
# The models that are compared, each at the limit that did best on the "dev" texts.
COMPARED = {
    "tracer": ("PII-Tracer (Perplexity)", 0.15, "0.79 GB"), "meridian": ("MeridianPII hi v2", 0.3, "64 MB"), "detars": ("DeTars-PII", 0.5, "0.87 GB"),
    "privacy-filter": ("privacy-filter (OpenAI)", 0.5, "2.8 GB"), "gliner-edge": ("gliner-pii-edge", 0.3, "46 MB"),
    "presidio": ("Presidio with spaCy large", 0.5, "0.4 GB"),
}
FLOORS = [0.05, 0.1, 0.15, 0.2, 0.3, 0.4, 0.5, 0.6, 0.7, 0.8, 0.9, 0.95]


# ---- The models. Each gives (start, end, "name" or "address", score) for a text. ----

def own_models():
    from parda.names import download, is_downloaded
    if not is_downloaded(MODELS / "ai"):
        print("Downloading Parda's models once, 0.86 GB", flush=True)
        download(MODELS / "ai")
    return MODELS / "ai"


def parda_ai():
    """What Parda uses: PII-Tracer and Meridian together, with its limits and word lists."""
    from parda.names import Finder
    find = Finder(own_models()).find
    return lambda text: [(*g, 1.0) for g in find(text)]


def tracer():
    from parda.names import Tracer
    return Tracer(own_models() / "tracer").find


def meridian():
    from parda.names import Meridian
    return Meridian(own_models() / "meridian", floor=0.05).find


def privacy_filter():
    """OpenAI's filter labels tokens the way PII-Tracer does, so the same reading of its labels works."""
    import torch
    from tokenizers import Tokenizer
    from transformers import AutoModelForTokenClassification

    from parda.names import Tracer

    class Filter(Tracer):
        KINDS = ["account", "address", "date", "email", "name", "phone", "url", "secret"]

        def __init__(self, folder):
            self.lean = 0.0
            self.tokenizer = Tokenizer.from_file(str(folder / "tokenizer.json"))
            self.model = AutoModelForTokenClassification.from_pretrained(folder, dtype=torch.float32, local_files_only=True).eval()

        def _read(self, ids):
            with torch.no_grad():
                return self.model(input_ids=torch.tensor([ids])).logits[0].float().numpy()
    return Filter(MODELS / "privacy-filter").find


def gliner_edge():
    from gliner import GLiNER
    model = GLiNER.from_pretrained(str(MODELS / "gliner-edge"), load_onnx_model=True, onnx_model_file="onnx/model_quint8.onnx", local_files_only=True)
    kinds = {"name": "name", "first name": "name", "last name": "name", "location address": "address", "location street": "address"}
    return lambda text: [(g["start"], g["end"], kinds[g["label"]], g["score"]) for g in model.predict_entities(text, list(kinds), threshold=0.05)]


def presidio():
    """Finds no street addresses, only names."""
    from presidio_analyzer import AnalyzerEngine
    engine = AnalyzerEngine()
    return lambda text: [(g.start, g.end, "name", g.score) for g in engine.analyze(text, language="en", entities=["PERSON"])]


def detars():
    from detars_pii import Detector
    model = Detector(MODELS / "detars")
    kinds = {"person": "name", "address": "address"}
    return lambda text: [(g["start"], g["end"], kinds[g["label"]], g["score"]) for g in model.detect(text) if g["label"] in kinds]


# ---- Reading and scoring ----

def read(part, names):
    GUESSES.mkdir(exist_ok=True)
    texts = data.load(part)
    for name in names:
        started = time.perf_counter()
        find = globals()[name.replace("-", "_")]()
        loaded, guesses, took = time.perf_counter() - started, [], []
        for t in texts[:8]:
            find(t.text)  # the first few are always slower
        for t in texts:
            began = time.perf_counter()
            found = find(t.text)
            took.append((time.perf_counter() - began) * 1000)
            guesses.append([[int(g[0]), int(g[1]), g[2], round(float(g[3]), 4)] for g in found])
        speed = {}
        plain = " ".join(t.text for t in data.load("dev") if t.source in ("chat", "email", "document")).split()
        for words in (30, 150, 700, 3000):
            began = time.perf_counter()
            for n in range(3):
                find(" ".join(plain[n:n + words]))
            speed[words] = round((time.perf_counter() - began) * 1000 / 3)
        (GUESSES / f"{part}-{name}.json").write_text(json.dumps({"guesses": guesses, "ms": took, "load": loaded, "speed": speed}))
        print(f"{name}: loaded in {loaded:.1f} s, a text takes {sorted(took)[len(took) // 2]:.0f} ms, slowest {max(took):.0f} ms", flush=True)


def score(texts, guesses, name_floor, address_floor):
    """For names and addresses: how much stays visible, and how much harmless text gets hidden."""
    seen, missed, alarms, words, touched, harmless = {}, {}, {}, 0, 0, 0
    for t, found in zip(texts, guesses):
        found = [whole_words(t.text, g) for g in found if g[3] >= (name_floor if g[2] == "name" else address_floor)]
        for p in t.private:
            if p.kind not in ("name", "address"):
                continue
            hidden = all(any(a <= p.start + w.start() and p.start + w.end() <= b for a, b, _ in found)
                         for w in re.finditer(LETTER + "+", t.text[p.start:p.end]) if _tells_something(w[0], p.kind))
            groups = {"all", t.source, t.people, t.people + " in English" if t.source not in ("hinglish", "hindi") else t.source}
            for group in ((p.kind, g) for g in groups):
                seen[group] = seen.get(group, 0) + 1
                missed[group] = missed.get(group, 0) + (not hidden)
        allowed = [(p.start, p.end) for p in t.private] + t.either_way
        wrong = [g for g in found if not any(g[0] < b and a < g[1] for a, b in allowed)]
        words += len(t.text.split())
        for _, _, kind in wrong:
            alarms[kind] = alarms.get(kind, 0) + 1
        if not t.private:
            harmless += 1
            touched += bool(wrong)
    return {"missed": {g: missed[g] / seen[g] for g in seen}, "counted": seen, "alarms": {k: 1000 * n / words for k, n in alarms.items()},
            "harmless touched": touched / harmless}


def whole_words(text, guess):
    start, end, kind = guess[:3]
    while start < end and not re.match(LETTER, text[start]):
        start += 1
    while end > start and not re.match(LETTER, text[end - 1]):
        end -= 1
    while 0 < start < len(text) and re.match(LETTER, text[start - 1]):
        start -= 1
    while end < len(text) and re.match(LETTER, text[end]):
        end += 1
    return start, end, kind


def _tells_something(word, kind):
    return len(word) >= 2 if kind == "name" else len(word) >= 4 or any(c.isdigit() for c in word)


def compare(part):
    texts = data.load(part)
    for file in sorted(GUESSES.glob(f"{part}-*.json")):
        kept = json.loads(file.read_text())
        print(f"\n{file.stem}: {sorted(kept['ms'])[len(texts) // 2]:.0f} ms per text")
        print("  floor   names missed: all, in English texts: indian western other, hindi hinglish | addresses missed | false alarms per 1000 words, names addresses | harmless texts touched")
        for floor in FLOORS:
            r = score(texts, kept["guesses"], floor, floor)
            m = r["missed"]
            print(f"  {floor:<5}  " + " ".join(f"{m[('name', g)]:>8.1%}" for g in ("all", "indian in English", "western in English", "other in English", "hindi", "hinglish")) +
                  f"  | {m[('address', 'all')]:>8.1%}  | {r['alarms'].get('name', 0):>6.2f} {r['alarms'].get('address', 0):>6.2f}  | {r['harmless touched']:>6.1%}")


# ---- The report ----

def through_parda(texts, guesses):
    """Send every text through the real vault, new for each text. guesses are what the AI found, or None without it.

    Returns the (missed, seen) count for each (kind, group), and the harmless places that were hidden as (kind, value).
    """
    count, wrong, touched = {}, [], 0
    for n, t in enumerate(texts):
        vault = Vault(bytes(range(32)))
        if guesses:
            vault.learn(t.text, [g[:3] for g in guesses[n]])
        masked, _ = vault.mask(t.text)
        assert vault.restore(masked) == t.text and vault.mask(t.text)[0] == masked
        found = [(f.start, f.end, f.kind) for f, _ in vault._find(t.text, "personal", True, "")]
        for p in t.private:
            value = t.text[p.start:p.end]
            if p.kind in ("name", "address"):
                hidden = all(any(a <= p.start + w.start() and p.start + w.end() <= b for a, b, _ in found)
                             for w in re.finditer(LETTER + "+", value) if _tells_something(w[0], p.kind))
            else:
                hidden = value not in masked
            for group in ("all", t.people if t.source not in ("hinglish", "hindi") else t.source):
                missed, seen = count.get((p.kind, group), (0, 0))
                count[p.kind, group] = missed + (not hidden), seen + 1
        allowed = [(p.start, p.end) for p in t.private] + t.either_way
        extra = [(kind, t.text[a:b]) for a, b, kind in found if not any(a < y and x < b for x, y in allowed)]
        wrong += extra
        touched += bool(extra) and not t.private
    return count, wrong, touched


def report(part):
    texts = data.load(part)
    words = sum(len(t.text.split()) for t in texts)
    harmless = sum(not t.private for t in texts)
    kept = {file.stem.partition("-")[2]: json.loads(file.read_text()) for file in GUESSES.glob(f"{part}-*.json")}
    ai = kept["parda-ai"]
    rules, both = through_parda(texts, None), through_parda(texts, ai["guesses"])

    def share(result, kind, group="all"):
        missed, seen = result[0].get((kind, group), (0, 0))
        return f"{missed / seen:.1%}" if seen else "-"
    out = [f"# Results on the {part} texts", "",
           f"{len(texts)} made-up texts, {words:,} words: chats, emails, documents, code, data files, Hindi and Hinglish. {harmless} of them hold nothing "
           "private. " + ("This is a rerun: Parda has been fixed with these texts since. The numbers to quote are those of the one locked run, "
                          "in bench/results.md." if part == "test" else "These texts were used for tuning."), "",
           "## What gets through Parda", "", "| Kind | In the texts | Missed, rules only | Missed, with AI |", "|---|---|---|---|"]
    kinds = sorted({kind for kind, _ in both[0]}, key=lambda k: (k not in ("name", "address"), k))
    out += [f"| {kind} | {both[0][kind, 'all'][1]} | {share(rules, kind)} | {share(both, kind)} |" for kind in kinds]
    out += ["", "An address counts as hidden when its street and area are. House numbers, cities and PIN codes stay visible on purpose.", "",
            "## Harmless text that gets hidden", "", "| | Rules only | With AI |", "|---|---|---|",
            f"| Wrongly hidden, per 1,000 words | {1000 * len(rules[1]) / words:.2f} | {1000 * len(both[1]) / words:.2f} |",
            f"| Harmless texts changed | {rules[2]} of {harmless} | {both[2]} of {harmless} |", "",
            "## Whose names are missed", "", "| | Names | Missed, with AI |", "|---|---|---|"]
    out += [f"| {label} | {both[0]['name', g][1]} | {share(both, 'name', g)} |" for g, label in (
        ("indian", "Indian names, English text"), ("western", "Western names, English text"), ("other", "Other names, English text"),
        ("hinglish", "Hinglish text"), ("hindi", "Hindi text")) if ("name", g) in both[0]]
    out += ["", "## The models that were compared", "", "Names and addresses only. Each model runs at the limit that did best on the tuning texts.", "",
            "| Model | Names missed | Addresses missed | Wrongly hidden, per 1,000 words | 150 words take | Download |", "|---|---|---|---|---|---|"]
    rows = {"parda-ai": ("**Parda: PII-Tracer + MeridianPII**", 0, "0.86 GB"), **COMPARED}
    for name, (label, floor, size) in rows.items():
        if name in kept:
            r = score(texts, kept[name]["guesses"], floor, floor)
            out.append(f"| {label} | {r['missed']['name', 'all']:.1%} | {r['missed']['address', 'all']:.1%} | {sum(r['alarms'].values()):.1f} "
                       f"| {kept[name]['speed']['150']} ms | {size} |")
    if part == "test":
        out += ["", "## Earlier locked tests", "", "Two tests were opened before this one. Their mistakes were read and fixed, so they became tuning texts.", "",
                "| | Names missed | Addresses missed | Wrongly hidden, per 1,000 words | What it showed |", "|---|---|---|---|---|",
                "| First (dev_cases_2.py) | 8.5% | 11.8% | 5.8 | A name alone on its line, as under a letter, was taken for code |",
                "| Second (dev_cases_3.py) | 6.2% | 0.0% | 3.4 | All 7 account numbers next to an IFSC code were missed |"]
    out += ["", "## Added delay of the AI", "", "Measured on a MacBook Air M4. Every new text is read once.", "", "| Words | Time |", "|---|---|",
            *(f"| {int(w):,} | {ms / 1000:.2f} s |" for w, ms in ai["speed"].items()), ""]
    print("\n".join(out))
    if part == "dev":
        print("wrongly hidden by rules:", rules[1][:20], "\nwith AI:", both[1][:40])


if __name__ == "__main__":
    if len(sys.argv) == 1:
        read("test", ["parda-ai"])
        report("test")
    elif sys.argv[1] == "read":
        read(sys.argv[2], sys.argv[3:])
    elif sys.argv[1] == "score":
        compare(sys.argv[2])
    else:
        report(sys.argv[2])
