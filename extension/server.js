// The server as the extension's account: the account key, refreshed once on a 401; a key that cannot
// be refreshed is revoked. The popup and the series tab pass their state (server, key, refresh).
globalThis.Server = {
  async call(S, path, init = {}) {
    const store = (globalThis.browser ?? chrome).storage.local;
    const send = () => fetch(S.server + path, { ...init, headers: { ...init.headers, Authorization: "Bearer " + S.key } });
    const res = await send();
    if (res.status !== 401) return res;
    const body = new URLSearchParams({ grant_type: "refresh_token", refresh_token: S.refresh, client_id: "artifacts-extension" });
    const fresh = await fetch(S.server + "/oauth/token", { method: "POST", body });
    if (!fresh.ok) { await store.remove(["key", "refresh"]); S.key = undefined; throw new Error("revoked"); }
    const token = await fresh.json();
    S.key = token.access_token; S.refresh = token.refresh_token ?? S.refresh;
    await store.set({ server: S.server, key: S.key, refresh: S.refresh });
    return send();
  },
};
