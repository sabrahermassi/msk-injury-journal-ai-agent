// Every call to the API goes through callApi (a lint rule refuses fetch elsewhere), so an ended session is seen on any page.

let whenLoggedOut: () => void = () => {};

export function onLoggedOut(listener: () => void): void {
  whenLoggedOut = listener;
}

export async function callApi(path: string, init?: RequestInit): Promise<Response> {
  const response = await fetch(path, init);
  if (response.status === 401) {
    const body: { code?: unknown } | null = await response.clone().json().catch(() => null);
    if (body?.code === "no_session") whenLoggedOut(); // a wrong password is a 401 too, with another code
  }
  return response;
}
