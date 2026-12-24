import { useState } from "react";
import AgentPage from "./agent/AgentPage";
import JournalPage from "./journal/JournalPage";
import NewEntryPage, { type EntryKind } from "./journal/NewEntryPage";
import { useUploads } from "./documents/useUploads";
import SummaryPage from "./journal/SummaryPage";
import TodayPage from "./journal/TodayPage";

type Page = "today" | "agent" | "new" | "journal" | "summary";

const PAGES: { id: Page; label: string; tag?: string; icon: React.ReactNode }[] = [
  { id: "today", label: "Today", icon: <GridIcon /> },
  { id: "journal", label: "Search", icon: <SearchIcon /> },
  { id: "agent", label: "Ask your journal", tag: "AI agent", icon: <ChatIcon /> },
  { id: "summary", label: "Doctor summary", icon: <ClipboardIcon /> },
];

function App() {
  const [page, setPage] = useState<Page>("today");
  const [menuOpen, setMenuOpen] = useState(false); // phone only: the sidebar slides in
  const [agentVisit, setAgentVisit] = useState(0); // goes up each time Ask is opened: its counts reload
  const [journalVisit, setJournalVisit] = useState(0); // goes up each time the Journal is opened: it reloads
  const [summaryVisit, setSummaryVisit] = useState(0); // and for the Doctor summary
  const [newVisit, setNewVisit] = useState(0); // and for New entry

  // Notes deleted on New entry or in the Journal. Kept here because the Journal keeps its results while it is hidden.
  const [deletedNotes, setDeletedNotes] = useState<ReadonlySet<number>>(new Set());

  const uploads = useUploads();
  const [entryKind, setEntryKind] = useState<EntryKind>("note");

  function newEntry(kind: EntryKind) {
    setEntryKind(kind);
    go("new");
  }

  function noteDeleted(noteId: number) {
    setDeletedNotes((all) => new Set(all).add(noteId));
  }

  function go(to: Page) {
    if (to === "agent" && page !== "agent") setAgentVisit((n) => n + 1);
    if (to === "journal" && page !== "journal") setJournalVisit((n) => n + 1);
    if (to === "summary" && page !== "summary") setSummaryVisit((n) => n + 1);
    if (to === "new" && page !== "new") setNewVisit((n) => n + 1);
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
          onClick={() => newEntry(uploads.busy ? "pdf" : "note")}
        >
          <PlusIcon /> New entry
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
              <span className="nav-label">
                {item.label}
                {item.tag && <span className="badge">{item.tag}</span>}
              </span>
            </button>
          ))}
        </nav>

        <p className="sidebar-foot">Runs locally · your notes stay on this machine</p>
      </aside>
      {menuOpen && <div className="scrim" onClick={() => setMenuOpen(false)} />}

      {/* The Agent, Search and New entry stay mounted and are only hidden: switching tabs keeps the conversation
          (and an answer still being written), the search results, a draft note and half-typed PDF corrections. */}
      <div className="content">
        {page === "today" && (
          <div className="page">
            <TodayPage onViewAll={() => newEntry("note")} />
          </div>
        )}
        <div className="page" hidden={page !== "agent"}>
          <AgentPage visit={agentVisit} />
        </div>
        {newVisit > 0 && (
          <div className="page" hidden={page !== "new"}>
            <NewEntryPage visit={newVisit} kind={entryKind} onKind={setEntryKind} uploads={uploads} deleted={deletedNotes} onDeleted={noteDeleted} />
          </div>
        )}
        <div className="page" hidden={page !== "journal"}>
          <JournalPage visit={journalVisit} deleted={deletedNotes} onDeleted={noteDeleted} />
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

function PlusIcon() {
  return <Icon><path d="M12 5v14M5 12h14" /></Icon>;
}

function GridIcon() {
  return <Icon><path d="M4 4h7v9H4zM13 4h7v5h-7zM13 11h7v9h-7zM4 15h7v5H4z" /></Icon>;
}

function ChatIcon() {
  return <Icon><path d="M21 12a8 8 0 0 1-11.6 7.1L3 21l1.9-6.4A8 8 0 1 1 21 12Z" /></Icon>;
}

function SearchIcon() {
  return <Icon><circle cx="11" cy="11" r="7" /><path d="m20 20-4-4" /></Icon>;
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
