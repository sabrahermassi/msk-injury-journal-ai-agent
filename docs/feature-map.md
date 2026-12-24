# Feature map

What the app does, in the user's words, and where each part lives. Every web route goes to the TS API (`api/src/`), which calls Python (`app/`); the [API reference](redesign/api-reference.md) has the details.

| Name | What you can do | Where on the page | Web code | Main route |
| --- | --- | --- | --- | --- |
| **Today** | See your pain chart and your five latest notes. Each page has small cards on its right; on a narrow window they sit below. | "Today" (the first page) | `web/src/journal/TodayPage.tsx` | `GET /api/journal/timeline`, `GET /api/journal/summary`, `POST /api/journal` |
| **Ask** | Ask a question about your notes and PDFs, and get an answer with its quotes. Ask it to save a note or remember a fact: nothing is saved until you confirm. See and delete what it remembers, at the bottom of the page. | "Ask your journal" | `web/src/agent/` | `POST /api/agent/stream` |
| **New entry** | Write a note, then correct the fields that were read from it. The latest notes are below, and you can delete one. | "+ New entry" | `web/src/journal/NewEntryPage.tsx`, `AddNote.tsx` | `POST /api/notes` |
| **Search** | Find notes by text, body part, minimum severity and dates. Without text or a minimum severity, documents show too. Delete a note from the results. | "Journal", under "Search your notes" | `web/src/journal/JournalPage.tsx`, `NoteList.tsx` | `POST /api/journal` |
| **Timeline** | See your pain level over time for one body part, as a chart or a table. | "Journal", under "How you've been feeling" | `web/src/journal/Timeline.tsx` | `GET /api/journal/timeline` |
| **Documents** | Upload medical PDFs, correct the fields that were read, and open or delete a saved PDF. | "Documents" | `web/src/documents/` | `POST /api/documents` |
| **Doctor summary** | See each injury with its notes and PDFs by date, show the treatments quoted from the notes, and print it. | "Doctor summary" | `web/src/journal/SummaryPage.tsx` | `GET /api/journal/summary` |

- **The agent** is what answers on the Ask page. It is never called an assistant.
- **The Journal** is one page with two features: Timeline and Search. Search there uses no language model; a question goes to Ask.
