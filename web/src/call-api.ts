// Every call to the API goes through callApi (a lint rule refuses fetch elsewhere), so an ended session is seen on any page.

let whenLoggedOut: () => void = () => {};
let login = 0; // goes up with each log in, so a late answer to an earlier one does not end the new one

export function onLoggedOut(listener: () => void): void {
  whenLoggedOut = listener;
}

export function newLogin(): void {
  login += 1;
}

export async function callApi(path: string, init?: RequestInit): Promise<Response> {
  const askedBy = login;
  const response = await fetch(path, init);
  if (response.status === 401) {
    const body: { code?: unknown } | null = await response.clone().json().catch(() => null);
    if (body?.code === "no_session" && askedBy === login) whenLoggedOut(); // a wrong password is a 401 too, with another code
  }
  return response;
}
