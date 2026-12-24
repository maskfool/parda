# Parda

Parda is a small Mac app that hides private info before Claude Code or Codex sends it. Keys, passwords, emails, Aadhaar and PAN numbers, names and addresses are swapped for fakes of the same shape. The answer comes back with your real values in it, so your chats, files and commands work as before.

![Private values are swapped for fakes before they are sent, and swapped back in the answer](docs/demo.svg)

*The values are made up. The fakes are Parda's real output; the model's answer is an example.*

- **A switch next to the mic.** A small pill in the windows of the Claude and ChatGPT apps, and an icon in the menu bar.
- **Pictures and documents too.** In a photo of an ID card, a screenshot, a PDF or a Word or Excel file, only the private parts are hidden.
- **Everything is checked on your Mac.** No account, no cloud, no analytics.
- **Nothing goes out unchecked.** If Parda crashes or cannot read something, the message is not sent.
- **Made for India too.** Aadhaar, PAN, IFSC, UPI, GSTIN, +91 numbers, Hindi and Hinglish text.
- **Measured.** [How much gets through](#how-well-it-works) is published, including the bad numbers.

> **Unofficial.** Parda is not made or approved by Anthropic or OpenAI. It changes requests on their way out, which Anthropic's gateway documentation advises against, and an update of their tools can break it. It was tested on macOS 27.2 on an Apple chip, with Claude Code 2.1.325 and Codex CLI 0.144.6 and 0.179.0.

## Install

You need a Mac and [uv](https://docs.astral.sh/uv/) (`brew install uv`).

```bash
uv tool install --managed-python "parda[ai] @ git+https://github.com/maskfool/parda"
```

```bash
parda install
```

Then close and reopen Claude, Codex and their terminal sessions. Only sessions that start after this are protected.

If the terminal does not find `parda`, run `uv tool update-shell` and open a new window. macOS may ask you to let Parda use its own Keychain entry. To place the pill next to the mic, choose "Let the pill find the mic…" in Parda's menu.

`parda install` makes `~/Applications/Parda.app`, starts it at login, and changes three files:

| File | What is added |
|---|---|
| `~/.claude/settings.json` | The address of the local proxy, and a certificate that is only valid for `anthropic.com` and `chatgpt.com` |
| `~/.codex/config.toml` | The local address for messages to the model. Analytics, feedback and ChatGPT connectors are turned off (connectors refuse to work through a proxy), and so is the setting that lets Codex go around a proxy that does not answer |
| `~/.codex/.env` | The address of the local proxy and the same certificate, for everything else that Codex sends |

**Names and addresses** need the optional AI part. Turn it on in Parda's menu: it downloads two models once (0.86 GB) and then works without the internet. Without it, Parda hides everything else.

**Update:** `uv tool upgrade parda`, then `parda install`.

**Remove:** run these in this order. The first one puts your old settings back.

```bash
parda uninstall
```

```bash
uv tool uninstall parda
```

## What it hides

| Level | Hidden |
|---|---|
| Only keys and passwords | API keys, passwords, private keys, cookies, logins in web addresses, and words you add yourself |
| **Personal info too** (default) | Also emails, phone numbers, cards, bank accounts, IFSC, UPI, Aadhaar, PAN, GSTIN and other ID numbers. With the AI: names and addresses |
| Strict | Also IP addresses and long random strings |

You can add words that are always hidden, such as a client's name, and import a `.env` file so that its values are hidden everywhere. Click a hidden value in the menu to never hide it again.

### Pictures and documents

![A made-up ID card, then the same card with black boxes, then with fake values](docs/pictures.png)

*A made-up card. The other two are Parda's real output.*

- **Pictures and scans:** a black box covers each private value. If the model needs to see a value there, choose "A fake value in the same place" in the menu. QR codes on ID cards are always covered.
- **PDFs:** a page with something private becomes a picture, so the text is really gone and not just covered. Other pages stay as they are.
- **Word, Excel and PowerPoint:** the values are swapped for fakes inside the file, which stays a normal file. Pictures in it are cleaned too.
- **What you cannot see is removed as well:** where a photo was taken, notes, authors, and older versions left in the file.

The changed copy only goes to the model. Your own file is never changed. If Parda cannot read a file, it asks before anything is sent, and no answer means no.

### The Chat tab and websites

Parda does not see what you type in ordinary chats, but it can clean something before you paste it:

1. Copy a text, a picture or files. You can also drop a file on the pill.
2. Press **⌃⌥C** (Control-Option-C). The pill or the menu bar says "Paste now".
3. Paste the clean copy into the chat.

To read an answer with your real values, copy it and press **⌃⌥V**. Clean copies of files are deleted after a day.

**The pill:** green is on, grey is off, amber is waiting for your answer, red is not protected. Switching off stops hiding new values. Values that were hidden before stay hidden, so running chats still make sense.

## How it works

```mermaid
sequenceDiagram
    participant T as Claude Code or Codex
    participant P as Parda, on your Mac
    participant S as Anthropic or OpenAI
    T->>P: Mail priya.nair@madeup-mail.in
    Note over P: Rules and AI find private values.<br/>The pairs are saved encrypted.
    P->>S: Mail userxb9qdn0l8k@bdmmggukms.in
    S-->>P: The answer, with fakes
    P-->>T: The answer, with real values
    Note over P: If a step fails, nothing is sent.
```

The same value always gets the same fake, so a chat looks the same on every turn and the provider's prompt caching keeps working. [docs/how-it-works.md](docs/how-it-works.md) follows one message through the code.

## How well it works

Measured on 399 made-up texts that were written and locked before the last changes to the code, then used once. All details are in [bench/results.md](bench/results.md).

| | Rules only | With AI |
|---|---|---|
| Names missed, of 574 | 100% | **5.6%** |
| Addresses missed, of 55 | 100% | **7.3%** |
| Keys, passwords, emails, phones, cards, bank details, Aadhaar and PAN missed, of 93 | 0% | 0% |
| Harmless places hidden by mistake, per 1,000 words | 0 | 1.8 |

Of the names, 3.8% of the Indian ones were missed, 7.6% of the Western ones, and 10% of those in Hinglish text. This was the third such test. The first two missed 8.5% and 6.2% of the names; the bugs they showed were fixed, and new texts were written each time. The texts come from the same author as the rules, so expect real text to do worse.

The models on their own, on the same texts, names and addresses only:

| Model | Names missed | Addresses missed | Wrongly hidden, per 1,000 words | 150 words take | Download |
|---|---|---|---|---|---|
| **PII-Tracer + MeridianPII, as used in Parda** | 5.9% | 5.5% | 2.4 | 135 ms | 0.86 GB |
| PII-Tracer (Perplexity) | 13.8% | 0.0% | 8.8 | 109 ms | 0.79 GB |
| MeridianPII hi v2 | 5.4% | 9.1% | 6.4 | 16 ms | 64 MB |
| DeTars-PII | 11.3% | 5.5% | 6.2 | 162 ms | 0.87 GB |
| privacy-filter (OpenAI) | 23.2% | 16.4% | 2.7 | 172 ms | 2.8 GB |
| gliner-pii-edge | 16.7% | 16.4% | 59.7 | 32 ms | 46 MB |
| Presidio with spaCy large | 22.3% | 96.4% | 21.0 | 9 ms | 0.4 GB |

**Speed and memory** on a MacBook Air M4: each new text is read once, which takes 0.14 s for 150 words and 2.9 s for 3,000. The AI uses 1.1 to 1.4 GB of memory while it works and about 0.4 GB when it rests.

## What it does not protect

No tool like this finds everything. Your own list of words and the `.env` import are the strongest protection.

**Not covered at all**
- What you type in the Chat tab of the Claude app, in ordinary chats in the ChatGPT app, on claude.ai and chatgpt.com, in phone apps and cloud sessions, unless you clean it first with ⌃⌥C. The pill says "Not here" in Claude's Chat tab. In the ChatGPT app it cannot tell the two apart, so it says "Code: on".
- What connectors such as Gmail or Drive fetch on the provider's side. If a connector call would send a private value, Parda asks first.
- Anything you sent before. Replace a real key that you have pasted into a chat.
- Voice input, and the chat history that Claude Code and Codex keep on your Mac.

**Still visible on purpose**
- Company names, amounts and other facts. Add a company name to your own list to hide it. Dates of birth are hidden in files, but not in what you type.
- Faces, signatures and stamps in pictures. Only text and codes are hidden.
- The first house number, the city and the PIN code of an address.
- Names in code, comments, file paths, and website and server addresses.

**Answers about part of a hidden value** are wrong, such as "the last four characters of this password". The model only knows the fake.

**Often missed**
- First names in small letters in short chats, such as "kal rahul mila tha".
- Passwords with no label next to them, unless they came from an imported `.env` file.
- Handwriting, and text in a picture that is so small or blurred that macOS cannot read it. If it looks like an ID card and the number cannot be read, Parda asks.

**Files that Parda does not clean, so it asks:** PDFs with more than 20 pages or a password, old `.doc` and `.xls` files, Office files with macros or a signature, zip files, sound and film.

**Not tested yet:** a message typed in the window of the ChatGPT app (its built-in Codex was tested without the window); the two shortcuts and dropping a file on the pill in a real chat window; Codex with an API key instead of a ChatGPT login; company accounts with their own ChatGPT server address; Macs with an Intel chip; long chats with the AI part on.

## Security

Parda protects you from sending private values to an AI provider by accident. It does not protect you from malware: a program that runs under your user account can read what Parda reads.

- It listens on `127.0.0.1` only, and refuses requests that come from web pages.
- Only traffic to `anthropic.com` and `chatgpt.com` is opened. Everything else passes through still encrypted.
- The certificate is made on your Mac, works for `anthropic.com` and `chatgpt.com` only, and is trusted by Claude Code, Codex and the scripts they run, not by your whole Mac. Its key is stored encrypted.
- Pairs of real and fake values are encrypted with AES-256-GCM. The key is in your Keychain. Pairs that were not used for 30 days are deleted, except those from an imported `.env` file.
- The log in `~/Library/Logs/Parda` holds counts and times, never values.
- The models are data files, pinned by SHA-256. No code is downloaded with them.

## If something goes wrong

| Problem | What to do |
|---|---|
| Claude Code or Codex cannot connect | Parda is not running. Open `~/Applications/Parda.app`, or run `parda status` to see why |
| You removed Parda with `uv` only | Install it again, then run `parda uninstall` |
| "Exposed" on the pill | Click it. Usually a session was opened before Parda and has to be reopened |
| An update of Claude Code or Codex broke it | `parda uninstall` puts your old settings back. Please open an issue |

## For developers

```bash
uv run --extra ai pytest
```

```bash
uv run --extra ai python -m bench.run
```

The second command repeats the benchmark. It downloads Parda's models if needed. What the other models found is kept in `bench/guesses`, so their rows can be checked without installing them.

## Credits

- [PII-Tracer](https://huggingface.co/perplexity-ai/PII-Tracer-MLX) by Perplexity, MIT licence.
- [MeridianPII hi v2](https://huggingface.co/plingampally/meridianpii-hi-v2) by plingampally, [CC BY 4.0](https://creativecommons.org/licenses/by/4.0/), used unchanged.
- [mitmproxy](https://mitmproxy.org), MIT licence.

Parda is under the [MIT licence](LICENSE). *Parda* means curtain in Hindi and Urdu.
