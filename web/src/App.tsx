import { useEffect, useLayoutEffect, useRef, useState } from "react";
import AgentPage from "./agent/AgentPage";
import JournalPage from "./journal/JournalPage";
import NewEntryPage, { type EntryKind } from "./journal/NewEntryPage";
import { useUploads } from "./documents/useUploads";
import SummaryPage from "./journal/SummaryPage";
import TodayPage from "./journal/TodayPage";
import DeletePage from "./auth/DeletePage";
import SettingsPage from "./auth/SettingsPage";
import Brand from "./Brand";
import Icon from "./Icon";

type Page = "today" | "agent" | "new" | "journal" | "summary" | "settings" | "delete";

const PAGES: { id: Page; label: string; tag?: string; icon: React.ReactNode }[] = [
  { id: "today", label: "Your progress", icon: <GridIcon /> },
  { id: "journal", label: "Search your journal", icon: <SearchIcon /> },
  { id: "agent", label: "Ask your journal", tag: "AI agent", icon: <ChatIcon /> },
  { id: "summary", label: "Doctor summary", icon: <ClipboardIcon /> },
];

function App({ email, onLogOut, onDeleted }: { email: string | null; onLogOut: () => void; onDeleted: () => void }) {
  const [page, setPage] = useState<Page>("today");
  const [menuOpen, setMenuOpen] = useState(false); // phone only: the sidebar slides in
  const menuButton = useRef<HTMLButtonElement>(null);

  useEffect(() => {
    if (!menuOpen) return;
    const close = (event: KeyboardEvent) => {
      if (event.key !== "Escape") return;
      setMenuOpen(false);
      menuButton.current?.focus();
    };
    document.addEventListener("keydown", close);
    return () => document.removeEventListener("keydown", close);
  }, [menuOpen]);

  const [journalVisit, setJournalVisit] = useState(0); // goes up each time Search is opened: it reloads
  const [summaryVisit, setSummaryVisit] = useState(0); // and for the Doctor summary
  const [newVisit, setNewVisit] = useState(0); // and for New entry

  // Notes deleted on New entry or in Search. Kept here because Search keeps its results while it is hidden.
  const [deletedNotes, setDeletedNotes] = useState<ReadonlySet<number>>(new Set());

  // For Search: a question the agent could not answer, or "" for View all. A new object each time searches again.
  const [searchFor, setSearchFor] = useState<{ text: string } | null>(null);

  const [askFor, setAskFor] = useState<{ text: string } | null>(null); // a search handed to the agent

  const [edits, setEdits] = useState(0); // goes up with each corrected note: lists and counts reload
  const noteEdited = () => setEdits((n) => n + 1);

  const uploads = useUploads();
  const [entryKind, setEntryKind] = useState<EntryKind>("note");

  function newEntry(kind: EntryKind) {
    setEntryKind(kind);
    go("new");
  }

  function noteDeleted(noteId: number) {
    setDeletedNotes((all) => new Set(all).add(noteId));
  }

  // All pages share the window's scroll, so a page opened as far down as the one before it.
  useLayoutEffect(() => {
    window.scrollTo(0, 0);
  }, [page]);

  function go(to: Page) {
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
          ref={menuButton}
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
        <Brand />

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

        <div className="sidebar-foot">
          <button
            type="button"
            className="nav-item"
            aria-current={page === "settings" || page === "delete" ? "page" : undefined}
            onClick={() => go("settings")}
          >
            <GearIcon />
            <span className="nav-label">Settings</span>
          </button>
          <p>Your notes are shown only to you.</p>
        </div>
      </aside>
      {menuOpen && <div className="scrim" onClick={() => setMenuOpen(false)} />}

      {/* The Agent, Search, New entry and Settings stay mounted, only hidden: switching tabs keeps the conversation,
          the search results, a draft note, half-typed PDF corrections and a failed log out's message. */}
      <div className="content">
        {page === "today" && (
          <div className="page">
            <TodayPage
              edits={edits}
              onNewEntry={() => newEntry("note")}
              onViewAll={() => {
                setSearchFor({ text: "" });
                go("journal");
              }}
            />
          </div>
        )}
        <div className="page" hidden={page !== "agent"}>
          <AgentPage
            visible={page === "agent"}
            askFor={askFor}
            onSearch={(text) => {
              setSearchFor({ text });
              go("journal");
            }}
          />
        </div>
        {newVisit > 0 && (
          <div className="page" hidden={page !== "new"}>
            <NewEntryPage visit={newVisit} kind={entryKind} onKind={setEntryKind} uploads={uploads} deleted={deletedNotes} onDeleted={noteDeleted} edits={edits} onEdited={noteEdited} />
          </div>
        )}
        <div className="page" hidden={page !== "journal"}>
          <JournalPage visit={journalVisit} searchFor={searchFor} deleted={deletedNotes} onDeleted={noteDeleted} edits={edits} onEdited={noteEdited} onAsk={(text) => {
            setAskFor({ text });
            go("agent");
          }} />
        </div>
        <div className="page" hidden={page !== "summary"}>
          <SummaryPage visit={summaryVisit} edits={edits} />
        </div>
        <div className="page" hidden={page !== "settings"}>
          <SettingsPage email={email} onLogOut={onLogOut} onDelete={() => go("delete")} />
        </div>
        {page === "delete" && (
          <div className="page">
            <DeletePage onDeleted={onDeleted} onCancel={() => go("settings")} />
          </div>
        )}
      </div>
    </div>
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

function GearIcon() {
  return <Icon><circle cx="12" cy="12" r="3" /><path d="M10.3 3h3.4l.5 2.6 1.6.9 2.5-.9 1.7 3-2 1.7v1.8l2 1.7-1.7 3-2.5-.9-1.6.9-.5 2.6h-3.4l-.5-2.6-1.6-.9-2.5.9-1.7-3 2-1.7v-1.8L4 8.6l1.7-3 2.5.9 1.6-.9z" /></Icon>;
}

function MenuIcon() {
  return <Icon><path d="M4 6h16M4 12h16M4 18h16" /></Icon>;
}

export default App;
