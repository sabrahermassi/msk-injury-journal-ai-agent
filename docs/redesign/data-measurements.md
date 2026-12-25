# Measurements of the real journal

What `app.redesign.measure_data` printed on the real journal on 2026-12-12. It holds counts and averages only,
no note text. The system design and the benchmark use these numbers.

Only the owner runs it, on the real notes. It is the one eval that does not ask for an `_eval` database.

```bash
uv run --env-file .env python -m app.redesign.measure_data --user <email>
```

```text
Notes: 24
Length: 13,893 characters, about 3,474 tokens (average 145, longest 190)
Fits now: 11% of 32,768 (qwen2.5:3b), 85% of 4,096 (Ollama default)
Growth: 10 months with notes, 1.9 notes and about 311 tokens per month (dated notes only)
In a year: about 7,204 tokens, 22% of 32,768, 176% of 4,096
Empty fields (of 24 notes): note_date 5, body_part 6, injury 5, cause 6, severity 5
Body parts: 14 spellings, 10 after lowercase and without left/right
Chunks: 78 (3.2 per note)
Tokens are estimated as characters / 4.
```

How the numbers connect:

- **What 311 tokens a month is:** a projection from note dates, not a measure of when notes were saved.
  - It is the characters of the dated notes, divided by 4 and by the 10 calendar months from the first to the
    last note date. That span counts every month in between, including months without notes. The script's
    label "months with notes" means this span.
  - The 5 notes without a date are left out, so it is not 1.9 notes × 145 tokens (about 276).
  - A note's date is the day of the event, which can be earlier than the day it was entered, and it can be
    edited later.
- **How long until the 32,768-token context is full:** the 24 notes already in the prompt take about 3,474 tokens.
  - Dated notes only (311 a month): about 94 months, or about 8 years.
  - Undated notes arriving at the same share as today (24 notes in 10 months, about 350 tokens a month):
    about 84 months, or about 7 years.
  - So the estimate is 7 to 8 years.
- **Missing fields:** one in five notes or more misses a field (5 or 6 of 24), so every feature has to handle empty fields.
