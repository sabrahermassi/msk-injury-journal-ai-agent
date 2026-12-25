# MCP server (Project 4, step 13)

MCP (Model Context Protocol) is a standard way for an AI agent to use outside tools. With this
server, Claude Desktop, Claude Code or Cursor can search and question your injury journal: you ask
"what did my notes say about my knee in March?" in Claude Desktop, its model calls `askNotes`, and
the tool runs here, on your machine, on your database.

Code: `app/agent/mcp_server.py`. Tests: `tests/agent/test_mcp_server.py`.

## What it offers

| Tool | What it does |
|---|---|
| `searchNotes` | Finds notes and lists them, with filters |
| `askNotes` | Answers a question about the notes and saved PDFs, with quotes |
| `askDatabase` | Counts and ranks with one read-only SELECT |

They are the same tools the agent uses, from the same registry: same arguments, same checks, same
30 second timeout. The agent is unchanged.

`addNote` and `rememberFact` are not offered. A test fails if a tool that writes is ever exposed.

## Run it

Postgres and Ollama must be running (askNotes and searchNotes use the local models). Set `MCP_USER_EMAIL` in `.env` to the
email of your account: the server opens that journal only, and stops with a message when it is missing or unknown.

```
uv run --env-file .env python -m app.agent.mcp_server
```

It waits for a client on stdin. You normally don't start it yourself: the client starts it.

## Connect Claude Desktop

1. Find the two absolute paths, from the repo folder: `which uv` (where uv is) and `pwd` (the repo).
2. Open the config file (it may already hold the app's own settings; keep them):
   `open -e ~/Library/Application\ Support/Claude/claude_desktop_config.json`
3. Add an `mcpServers` section at the top level, next to the existing keys, with your paths:

```json
{
  "mcpServers": {
    "injury-journal": {
      "command": "/absolute/path/to/uv",
      "args": [
        "run", "--directory", "/absolute/path/to/repo",
        "--env-file", "/absolute/path/to/repo/.env",
        "python", "-m", "app.agent.mcp_server"
      ]
    }
  }
}
```

4. Quit Claude Desktop with Cmd+Q (closing the window leaves it running) and open it again. It reads
   the file only at start.
5. Whether Claude asks before each tool call depends on its permission setting. In Auto mode it runs
   these read-only tools without asking. To approve each call and see the SQL first, turn Auto off.

Check it loaded: `grep injury ~/Library/Logs/Claude/main.log | tail -n 3` should say
`Connected to injury-journal (3 tools)`. The server's own log (errors, tool name and seconds) is
`~/Library/Logs/Claude/mcp-server-injury-journal.log`. Then, in a new chat, ask "Use the
injury-journal tools: how many notes do I have?"

## Security

- **Read only.** Only the three read tools are offered. Writing needs the Confirm button in the web
  app.
- **askDatabase:** one checked SELECT, run as the read-only database user, so even a wrong query
  cannot change data. Its low-confidence confirm is not used here, and the client may not ask either
  (Auto mode doesn't): safety comes from the server's checks, not from an Allow button.
- **Prompt injection:** note text comes back with the step 12 data label, because an outside
  agent can be prompt injected too.
- **Emergency check:** the same check as the web page (the two lists, then Llama Guard if `GUARD_MODEL` is
  set), on askNotes' question and searchNotes' query. A crisis gets only the crisis message and the tool does
  not run; a medical emergency gets the warning on top of the result. **askDatabase is not checked:** it takes
  only SQL, so the check never sees the user's words for that tool.
- **Advice questions:** the phrase list the web page uses, on the same question and query. A match without a
  medical warning gets the refusal and the tool does not run. It sees a tool's arguments, not the whole
  question, and askDatabase is not checked
  ([limits](../redesign/pdf-ingestion-spec.md#advice-questions-measured)).
- **Advice in an answer:** askNotes checks its own answer, as on the web page. searchNotes and askDatabase return saved data.
- **Local only (stdio).** The client starts the server as a program on your machine; nothing on the
  network can reach it.
- **One user.** The server sets the user `demo` when it starts, and the tools never take a user id as an argument.
- **Logs** go to stderr (stdout carries the protocol) and hold the tool name, status and seconds,
  never the arguments or results.
- **What leaves your machine:** tool results go to the client's model. With Claude Desktop, quotes
  from your notes are sent to Anthropic. With a local client and model, nothing leaves.

## Production (Project 4.2)

The basic version is local and opens the journal of one account, named in `MCP_USER_EMAIL`. The production version serves over HTTPS (Streamable
HTTP), signs users in with OAuth and takes the user from the token. Because the tools never take a
user id, only the transport code in `serve()` and the way the user is chosen have to change.
