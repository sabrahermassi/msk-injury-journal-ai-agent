"""The one user of the app until there is a login.

Only the places where a request enters the app use it: the routers, the terminal programs, the MCP server and the
evals that read this user's synthetic notes. Every other function gets the user from its caller, with no default, so
a forgotten user is an error and never another person's notes (tests/test_user_id.py checks it).
"""

ONLY_USER = "demo"
