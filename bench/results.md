# Results on the test texts

399 made-up texts, 6,569 words: chats, emails, documents, code, data files, Hindi and Hinglish. 50 of them hold nothing private. These texts were written and locked before the last changes to Parda, and then used once.

## What gets through Parda

| Kind | In the texts | Missed, rules only | Missed, with AI |
|---|---|---|---|
| address | 55 | 100.0% | 7.3% |
| name | 574 | 100.0% | 5.6% |
| aadhaar | 6 | 0.0% | 0.0% |
| api key | 8 | 0.0% | 0.0% |
| bank account | 7 | 0.0% | 0.0% |
| card | 4 | 0.0% | 0.0% |
| email | 22 | 0.0% | 0.0% |
| ifsc | 7 | 0.0% | 0.0% |
| pan | 6 | 0.0% | 0.0% |
| password | 8 | 0.0% | 0.0% |
| phone | 25 | 0.0% | 0.0% |

An address counts as hidden when its street and area are. House numbers, cities and PIN codes stay visible on purpose.

## Harmless text that gets hidden

| | Rules only | With AI |
|---|---|---|
| Wrongly hidden, per 1,000 words | 0.00 | 1.83 |
| Harmless texts changed | 0 of 50 | 8 of 50 |

## Whose names are missed

| | Names | Missed, with AI |
|---|---|---|
| Indian names, English text | 210 | 3.8% |
| Western names, English text | 210 | 7.6% |
| Other names, English text | 70 | 2.9% |
| Hinglish text | 60 | 10.0% |
| Hindi text | 24 | 0.0% |

## The models that were compared

Names and addresses only. Each model runs at the limit that did best on the tuning texts.

| Model | Names missed | Addresses missed | Wrongly hidden, per 1,000 words | 150 words take | Download |
|---|---|---|---|---|---|
| **Parda: PII-Tracer + MeridianPII** | 5.9% | 5.5% | 2.4 | 135 ms | 0.86 GB |
| PII-Tracer (Perplexity) | 13.8% | 0.0% | 8.8 | 109 ms | 0.79 GB |
| MeridianPII hi v2 | 5.4% | 9.1% | 6.4 | 16 ms | 64 MB |
| DeTars-PII | 11.3% | 5.5% | 6.2 | 162 ms | 0.87 GB |
| privacy-filter (OpenAI) | 23.2% | 16.4% | 2.7 | 172 ms | 2.8 GB |
| gliner-pii-edge | 16.7% | 16.4% | 59.7 | 32 ms | 46 MB |
| Presidio with spaCy large | 22.3% | 96.4% | 21.0 | 9 ms | 0.4 GB |

## Earlier locked tests

Two tests were opened before this one. Their mistakes were read and fixed, so they became tuning texts.

| | Names missed | Addresses missed | Wrongly hidden, per 1,000 words | What it showed |
|---|---|---|---|---|
| First (dev_cases_2.py) | 8.5% | 11.8% | 5.8 | A name alone on its line, as under a letter, was taken for code |
| Second (dev_cases_3.py) | 6.2% | 0.0% | 3.4 | All 7 account numbers next to an IFSC code were missed |

## Since this run

These numbers come from the locked run on 24 December 2026 and were not updated afterwards. All 4 missed addresses were found by the AI alone but
lost by Parda's own code: three stood in a settings file (`street = "..."`), which was skipped as code, and one had only numbers
("H-1/88, Sector 52"). Both are fixed. Running the same texts again now gives 0% missed addresses, but Parda has been fixed with
them, so that is not an independent result.

Most of the names that are still missed are first names in small letters in short chats, the second name in a sentence, and names in
code comments, which the AI does not read.

## Added delay of the AI

Measured on a MacBook Air M4. Every new text is read once.

| Words | Time |
|---|---|
| 30 | 0.04 s |
| 150 | 0.14 s |
| 700 | 0.69 s |
| 3,000 | 2.91 s |
