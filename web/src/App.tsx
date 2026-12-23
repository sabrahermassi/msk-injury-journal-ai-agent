import { useState } from "react";
import AgentPage from "./agent/AgentPage";
import JournalPage from "./journal/JournalPage";
import NewEntryPage from "./journal/NewEntryPage";
import UploadPage from "./documents/UploadPage";
import SummaryPage from "./journal/SummaryPage";

type Page = "agent" | "new" | "journal" | "documents" | "summary";

const PAGES: { id: Page; label: string; icon: React.ReactNode }[] = [
  { id: "agent", label: "Ask your journal", icon: <ChatIcon /> },
  { id: "journal", label: "Journal", icon: <BookIcon /> },
  { id: "documents", label: "Documents", icon: <FileIcon /> },
  { id: "summary", label: "Doctor summary", icon: <ClipboardIcon /> },
];

// Five pages: the Agent for questions, New entry to write a note, the Journal to search notes and documents,
// Documents to upload medical PDFs, the Doctor summary to show at a visit.
// Project 4.1 design: a sidebar on the left (a top bar with a menu button on a phone).
function App() {
  const [page, setPage] = useState<Page>("agent");
  const [menuOpen, setMenuOpen] = useState(false); // phone only: the sidebar slides in
  const [journalVisit, setJournalVisit] = useState(0); // goes up each time the Journal is opened: it reloads
  const [documentsVisit, setDocumentsVisit] = useState(0); // the same for the Documents page
  const [summaryVisit, setSummaryVisit] = useState(0); // and for the Doctor summary

  // Notes deleted on New entry or in the Journal. Kept here because the Journal keeps its results while it is hidden.
  const [deletedNotes, setDeletedNotes] = useState<ReadonlySet<number>>(new Set());

  function noteDeleted(noteId: number) {
    setDeletedNotes((all) => new Set(all).add(noteId));
  }

  function go(to: Page) {
    if (to === "journal" && page !== "journal") setJournalVisit((n) => n + 1);
    if (to === "documents" && page !== "documents") setDocumentsVisit((n) => n + 1);
    if (to === "summary" && page !== "summary") setSummaryVisit((n) => n + 1);
    setPage(to);
    setMenuOpen(false);
  }

  return (
    <div className="app">
      <header className="topbar">
        <button
          type="button"
          className="menu-button"
          aria-label="Menu"
          aria-expanded={menuOpen}
          onClick={() => setMenuOpen((open) => !open)}
        >
          <MenuIcon />
        </button>
        <span className="brand-name">MSK Injury Journal</span>
      </header>

      <aside className={menuOpen ? "sidebar open" : "sidebar"}>
        <div className="brand">
          <span className="logo" aria-hidden="true">
            <HeartIcon />
          </span>
          <span>
            <span className="brand-name">MSK Injury Journal</span>
            <small>Your injury record</small>
          </span>
        </div>

        <button
          type="button"
          className="new-entry"
          aria-current={page === "new" ? "page" : undefined}
          onClick={() => go("new")}
        >
          <span aria-hidden="true">+</span> New entry
        </button>

        <nav aria-label="Pages">
          {PAGES.map((item) => (
            <button
              key={item.id}
              type="button"
              className="nav-item"
              aria-current={page === item.id ? "page" : undefined}
              onClick={() => go(item.id)}
            >
              {item.icon}
              {item.label}
            </button>
          ))}
        </nav>

        <p className="sidebar-foot">Runs locally · your notes stay on this machine</p>
      </aside>
      {menuOpen && <div className="scrim" onClick={() => setMenuOpen(false)} />}

      {/* The Agent, the Journal and the Documents stay mounted and are only hidden: switching tabs keeps the
          conversation (and an answer still being written), and the chart is already drawn when you come back. */}
      <div className="content">
        <div className="page" hidden={page !== "agent"}>
          <AgentPage />
        </div>
        {page === "new" && (
          <div className="page">
            <NewEntryPage deleted={deletedNotes} onDeleted={noteDeleted} />
          </div>
        )}
        <div className="page" hidden={page !== "journal"}>
          <JournalPage visit={journalVisit} deleted={deletedNotes} onDeleted={noteDeleted} />
        </div>
        <div className="page" hidden={page !== "documents"}>
          <UploadPage visit={documentsVisit} />
        </div>
        <div className="page" hidden={page !== "summary"}>
          <SummaryPage visit={summaryVisit} />
        </div>
      </div>
    </div>
  );
}

// Small inline icons: no icon package needed.
function Icon({ children }: { children: React.ReactNode }) {
  return (
    <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" strokeWidth="2"
      strokeLinecap="round" strokeLinejoin="round" aria-hidden="true">
      {children}
    </svg>
  );
}

function ChatIcon() {
  return <Icon><path d="M21 12a8 8 0 0 1-11.6 7.1L3 21l1.9-6.4A8 8 0 1 1 21 12Z" /></Icon>;
}

function BookIcon() {
  return <Icon><path d="M4 19.5A2.5 2.5 0 0 1 6.5 17H20V3H6.5A2.5 2.5 0 0 0 4 5.5v14Z" /><path d="M8 7h8M8 11h6" /></Icon>;
}

function FileIcon() {
  return <Icon><path d="M14 3H7a2 2 0 0 0-2 2v14a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V8l-5-5Z" /><path d="M14 3v5h5M9 13h6M9 17h6" /></Icon>;
}

function ClipboardIcon() {
  return <Icon><rect x="6" y="4" width="12" height="17" rx="2" /><path d="M9 4V3h6v1M9 11h6M9 15h6" /></Icon>;
}

function MenuIcon() {
  return <Icon><path d="M4 6h16M4 12h16M4 18h16" /></Icon>;
}

function HeartIcon() {
  return (
    <Icon>
      <path d="M19 14c1.5-1.5 3-3.2 3-5.5A5.5 5.5 0 0 0 16.5 3c-1.8 0-3 .5-4.5 2-1.5-1.5-2.7-2-4.5-2A5.5 5.5 0 0 0 2 8.5c0 2.3 1.5 4 3 5.5l7 7Z" />
      <path d="M3.2 12.5h4.3l1.5-3 3 6 1.5-3h7.3" />
    </Icon>
  );
}

export default App;
