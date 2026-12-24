# How Parda works

## One message, step by step

You ask Claude Code: *"Why can Priya Nair not log in? Look at .env"*.

1. **The message reaches Parda instead of Anthropic.** `parda install` put `HTTPS_PROXY` in Claude Code's settings, so its traffic goes to `127.0.0.1:47600`. Codex has a setting for the model's address, so its messages go to `127.0.0.1:47601`. Everything else that Codex sends takes the same way as Claude Code's traffic, through `~/.codex/.env`.
2. **Parda opens it.** Claude Code trusts a certificate that Parda made on this Mac. It is valid for `anthropic.com` and `chatgpt.com` only.
3. **Rules look for private values** in every text of the request: the prompt, file contents, tool inputs and command output.
4. **The AI looks for names and addresses**, if it is on. It reads only texts that are new since the last answer.
5. **Every value gets a fake** of the same shape, and the pair is saved in an encrypted file before anything is sent.
6. **The request goes out.** The model reads "Why can Sovrarik Sovmovane not log in?".
7. **The answer streams back.** Fakes become real values again while the text arrives. If the model asks to edit a file or run a command, that has the real values too, so your files never get fakes in them.

If any step fails, Parda answers with an error and sends nothing.

## The files

| File | Job |
|---|---|
| `detect.py` | The rules. Says where each private value starts and ends |
| `names.py` | The optional AI for names and addresses |
| `vault.py` | Makes the fakes, remembers the pairs, swaps both ways |
| `proxy.py` | Takes requests apart, uses the three files above, restores answers |
| `files.py` | Opens a file with the right one of the next three. Also finds files that stand as base64 inside a text |
| `pictures.py` | Reads the text in a picture with macOS's own text recognition, and hides the private parts |
| `pdf.py` | The same for PDFs, plus everything in a PDF that no page shows |
| `office.py` | Swaps values inside Word, Excel and PowerPoint files |
| `clipboard.py` | Clean copies for chats that Parda does not see, and the two shortcuts |
| `app.py` | The pill, the menu and the questions |
| `mic.py` | Finds the mic button in the Claude and Codex windows, so the pill can sit next to it |
| `install.py` | The `parda` command: connects both tools, makes the app, and undoes it all |
| `words.py` | Word lists: common Hindi words, cities, words that are never names |
| `bench/` | The test texts, the benchmark and its results |

### detect.py: the rules

Five ways to notice a value, from sure to less sure:

- **Known formats**, such as `sk-proj-…` or `AKIA…`.
- **Checksums.** Cards (Luhn) and Aadhaar numbers (Verhoeff) have a check digit, so most random 12-digit numbers are not taken for an Aadhaar.
- **The words around it**: `DB_PASSWORD=`, "password is", "account number", also in tables and SQL.
- **How random it looks**, for keys of unknown services. Git hashes, UUIDs and request ids are left alone.
- **Text in another form.** Base64, hex and the output of `xxd` or `od` are decoded and checked too. This came from a real test: when something looked odd to the model, it dumped the file as hex to look closer, and the values went out in that form.

### names.py: the AI

Names have no format, so rules cannot find them. Two small models do it together:

- **PII-Tracer** (Perplexity, 0.6 billion parameters) decides. It understands context well, but is weak in Hinglish and often misses the second name in "Priya and Rohan".
- **MeridianPII** (58 MB) was trained on Hindi and Hinglish. Its finds count in those texts, and in English only on lines where PII-Tracer already found a name.

Together they hid harmless words less than half as often as MeridianPII alone (2.4 against 6.4 per 1,000 words), and missed about as few names. Code and log lines are skipped, because names in code are mostly variables. After ten minutes without work the models leave memory.

PII-Tracer's own loader runs Python code from its download page. Parda has its own instead, about 80 lines for Apple's MLX, and downloads only data files whose SHA-256 is written in the source.

### vault.py: the fakes

- **Always the same fake for the same value.** A fake is computed from the value and a secret key, not picked at random. If a chat looked different on the next turn, the provider's prompt cache would miss and every message would cost more.
- **Same shape.** A fake key keeps its prefix, a fake email keeps `.in`, a fake IFSC code keeps the bank. The model can still reason about them.
- **Never someone's real number.** Fake cards and Aadhaar numbers fail their checksum on purpose.
- **Names word by word.** "Priya Nair" and "Priya" share a fake first name, so an answer that uses only the first name can be turned back.
- **The AI only finds, the vault hides.** What the AI found in a text is stored with a fingerprint of that text, so the result is the same on every turn, also after a restart.

### pictures.py, pdf.py and office.py: files

**Reading a picture once is not enough.** macOS shrinks big pictures before it reads them, and it misreads letters: a password with one wrong letter would not be found again. So a picture is read as a whole, in overlapping squares, and enlarged. A value is hidden if any of the readings finds it.

**The rules need text, and a picture has only words with places.** The words are put together in several ways: line by line, as a table, as a form with labels on the left, and as labels with the value below. "Password" at the top of a column then belongs to every value under it.

**Hide, then read again.** After the boxes are drawn, the picture is read once more, up to six times. If something private is still there, more is covered. If that does not end, Parda asks instead of sending.

**Black box or fake value.** Both are drawn into the pixels, so there is nothing to take off. The fake is the same one as in text, so an answer that uses it comes back with your real value. Some things always get a box: QR codes, private keys, and the lines at the bottom of a passport, because parts of those are check digits.

**A PDF can hold more than it shows:** older versions, attached files, layers, comments, text under a black rectangle, the cut-off part of a picture. Pages with something private become pictures with the cleaned text behind them. If there is anything on the list above, the whole file is made again from what can be seen.

**A Word or Excel file is a zip file with XML in it.** Word can cut "priya@realmail.in" into five pieces, one for each change of format. Parda joins them, finds the values, and writes the fakes back into the same places. Everything else stays letter for letter as it was, because Word refuses files with small changes in their structure. Pictures and documents inside are cleaned in the same way. Macros and signed files are not opened; Parda asks.

**Files inside texts.** A web page, a notebook or an email can hold a whole picture as base64. No model can look at that, so if it has something private, a short mark takes its place, and the real one comes back when the model edits the file.

### clipboard.py: chats that Parda does not see

Parda does not open the traffic of the Chat tab or of websites. For those, ⌃⌥C puts a clean copy of the clipboard in its place. The clipboard changes only when everything on it is clean. If something fails, or you copied something else in the meantime, Parda says so and leaves it alone.

### proxy.py: the traffic

- **Fails closed.** mitmproxy forwards a request unchanged if an add-on crashes. For this app that would be a leak, so every step is wrapped: any error becomes an answer with status 400, and nothing is sent.
- **Restoring a stream.** A fake can arrive cut in two, as `Sovra` and `rik`. The end of each piece is held back while it could be the start of a fake.
- **Signed parts stay as they are.** The provider rejects a chat if one letter of a thinking block changes.
- **Connectors get real values or nothing.** Mail to a fake address would go nowhere, so Parda asks you first.

### app.py, mic.py and install.py: the Mac part

- The pill cannot be a real button inside Claude's window, because that app is signed. It is a small window of its own that follows the mic, found through macOS's Accessibility interface.
- `Parda.app` holds its own copy of Python, signed on your Mac. Permissions and the Keychain entry then belong to Parda and not to every Python script.
- The settings of both tools are changed only after the app runs, and restored before it stops. So neither tool ever points at a Parda that is not there.
- Your old settings files are kept encrypted, because they can hold keys. If you changed a file after installing, uninstalling takes out only Parda's own lines.

## Choices and their price

| Choice | Instead of | Why | Price |
|---|---|---|---|
| Rules first, AI only for names and addresses | One AI model for everything | Rules are faster, testable, and right about fixed formats | Two systems to maintain |
| Small models made for this | A general local model such as Qwen | A prompt of 150 words takes 0.14 s | Another 1.1 to 1.4 GB of memory |
| Realistic fakes | `[EMAIL_1]` | Code that checks formats still works, and the model does not comment on them | A fake could be mistaken for a real value in a screenshot |
| A proxy | Claude Code's hooks | Hooks can block a typed prompt but not rewrite it | It depends on how the tools talk to their servers |
| Stop when unsure about a file | Send it with a warning | A warning comes too late | Sometimes a question |
| Private pages of a PDF become pictures | Removing the text from the page | Fonts, forms and old versions hide copies in too many places | A bigger file, and a slightly less sharp page |
| A clean copy on the clipboard for the Chat tab | A certificate that the whole Mac trusts | It would open the traffic of every website | You have to press a shortcut |

## How it was tested

- **Leaks:** a pretend server records every byte. Planted values must not show up, also not as base64, hex or spaced-out letters. A separate check hid and restored 72,000 random values with no failure.
- **Accuracy:** three sets of made-up texts, each written and locked by its SHA-256 before the code changed for the last time, then opened once. After a set was opened, its mistakes were read and it became a tuning set, and a new one was written. Only the third result is quoted.
- **Training a model** was planned if Indian names were missed at least 10 points more often than Western ones. It was the other way round (3.8% and 7.6%), so it was skipped.
- **Files:** random made-up ID cards, screenshots, tables and documents, with the private values in known places. For pictures, every pixel of a value should be under a box. The last round had 600 pictures, half of them with very small letters: every secret was covered, apart from a few pixels at the edge of a box and once the letters `ghp` that every GitHub key starts with. The last 200 PDFs and 1,200 Office files had nothing private left. Earlier rounds did find misses in pictures, about one in a hundred, and each was fixed, so rare misses in small or blurred text are still possible. Ordinary files that come with macOS were used to look for false alarms.
- **What those tests found:** password columns that stand so close to the next one that macOS reads the row as one line; a picture whose end is missing, which macOS shows empty while other programs still show its upper part; small text in a turned picture; an "@" read as an "e"; and pictures inside web pages. Each was a leak, and each has a test now.
- **With the real tools:** Claude Code 2.1.325 and Codex CLI 0.144.6 and 0.179.0 read, edited and ran made-up files through Parda with the AI on. No planted value left the Mac, and every file and answer had the real values. Both also looked at a made-up ID card, a screenshot and a PDF, and saw only the boxes or the fakes. Asked for the number on the card with fakes in it, both wrote the real one into the file. With Parda switched off, neither tool got a message out.
- **What that showed:** the first try with Codex 0.179 failed, because it no longer accepts a server address without https. It also goes around a proxy that does not answer, unless one setting is off. Both are why `parda install` now writes to `~/.codex/.env` too.
- **Installing:** install, update, uninstall, and removing it in the wrong order, in a made-up home folder. All settings files came back byte for byte.
