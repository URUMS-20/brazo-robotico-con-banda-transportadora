const panel = document.getElementById("esp-now");
if (panel) {
  const status = panel.querySelector("output");
  const el = name => panel.querySelector(`[name="${name}"]`);
  const lines = name => el(name).value.split("\n").map(s => s.trim()).filter(Boolean);
  const gates = name => lines(name).map(line => {
    const [mac, flag] = line.split("/");
    return {mac: mac.trim(), flag: flag?.trim()};
  });
  let loaded = false, message = "";
  async function api(payload) {
    const result = await fetch("/api/esp-now", payload ? {
      method: "POST", headers: {"Content-Type": "application/json"}, body: JSON.stringify(payload)
    } : {cache: "no-store"});
    const body = await result.json();
    if (!result.ok) throw new Error(body.error || "Error ESP-NOW");
    return body;
  }
  async function run(fn) {
    try { message = ""; await fn(); }
    catch (e) { message = e.message; status.textContent = message; }
  }
  panel.querySelector("[data-save-now]").onclick = () => run(async () => {
    const peers = lines("peers").map(line => {
      const [mac, flags] = line.split("/");
      return {mac: mac.trim(), out: flags ? flags.split(",").map(s => s.trim()).filter(Boolean) : []};
    });
    await api({action:"save", channel:el("channel").valueAsNumber, peers, before:gates("before"), after:gates("after")});
    message = "Configuración guardada.";
  });
  panel.querySelector("[data-send-now]").onclick = () => run(async () => {
    await api({action:"send", mac:el("target").value.trim(), flag:el("flag").value.trim()});
    message = "Envío solicitado. Revisa ACK.";
  });
  async function refresh() {
    try {
      const state = await api();
      if (!loaded) {
        loaded = true;
        el("channel").value = state.config.channel;
        el("peers").value = state.config.peers.map(p => p.mac + (p.out.length ? "/" + p.out.join(",") : "")).join("\n");
        for (const key of ["before", "after"]) el(key).value = state.config[key].map(g => g.mac + "/" + g.flag).join("\n");
      }
      status.textContent = [state.local ? `MAC local ${state.local} · ${state.peers.length} en tabla`
        : "ESP-NOW sin respuesta", state.error, message].filter(Boolean).join(" · ");
      panel.querySelector("pre").textContent = state.events.slice(-8).reverse()
        .map(event => `${event.event} ${event.mac} ${event.flag}`).join("\n");
    } catch (e) { status.textContent = e.message; }
    finally { setTimeout(refresh, 1000); }
  }
  refresh();
}
