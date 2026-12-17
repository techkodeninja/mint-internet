"use strict";
(() => {
  const $ = id => document.getElementById(id);
  const state = {id:null, enabled:false, wifi:null, busy:false, rows:[], radios:[], powers:[]};
  const status = message => { $("manage-status").textContent = message; };
  function controls() {
    for (const name of ["load-wifi","load-clients","reboot-gateway"]) $(name).disabled = !state.enabled || state.busy;
    $("save-wifi").disabled = !state.enabled || state.busy || !state.wifi;
  }
  function clear() {
    state.wifi = null; state.rows = []; state.radios = []; state.powers = [];
    $("ssid-rows").replaceChildren(); $("radio-settings").replaceChildren();
    $("manage-controls").hidden = true; $("client-list").replaceChildren(); $("client-results").hidden = true;
  }
  document.addEventListener("mint-connection", event => {
    const c = event.detail;
    if (state.id === c.id && state.enabled === c.management_enabled) return;
    state.id = c.id; state.enabled = c.management_enabled; clear();
    status(state.enabled ? "Load the current gateway configuration to make changes." :
      c.gateway_login ? "Sign out and sign in with the gateway admin password to enable management." :
      "Management not enabled. Enter your gateway admin password under Settings to connect and save.");
    controls();
  });
  async function request(id, resource, body) {
    const response = await fetch("/api/v1/connections/" + encodeURIComponent(id) + "/" + resource,
      body === undefined ? {cache:"no-store",headers:{"X-Mint-Session":"required"}} : {method:"POST",headers:{"Content-Type":"application/json","X-Mint-Action":"confirmed","X-Mint-Session":"required"},body:JSON.stringify(body),cache:"no-store"});
    if (response.status === 401) { location.replace("/login"); throw new Error("Session expired."); }
    let result;
    try { result = await response.json(); } catch { throw new Error("Gateway request failed."); }
    if (!response.ok) throw new Error(result.error || "Gateway request failed.");
    return result;
  }
  function field(label, input) {
    const wrapper = document.createElement("label");
    const name = document.createElement("span"); name.textContent = label;
    wrapper.append(name,input);
    return wrapper;
  }
  function check(label, checked) {
    const input = document.createElement("input"); input.type = "checkbox"; input.checked = checked;
    return {input, wrapper:field(label,input)};
  }
  function render(wifi) {
    state.wifi = wifi; state.rows = []; state.radios = []; state.powers = [];
    const rows = $("ssid-rows"); rows.replaceChildren();
    for (const original of wifi.ssids) {
      const box = document.createElement("fieldset"), legend = document.createElement("legend");
      legend.textContent = "Network " + (original.index + 1) + (original.guest ? " · Guest" : "");
      box.append(legend);
      const name = document.createElement("input"); name.type = "text"; name.value = original.name; name.required = true; name.maxLength = 32;
      box.append(field("Wi-Fi name (SSID)",name));
      const password = document.createElement("input"); password.type = "password"; password.autocomplete = "new-password"; password.placeholder = "Leave blank to keep current password"; password.minLength = 8; password.maxLength = 63;
      password.disabled = !original.has_password; box.append(field("New Wi-Fi password",password));
      const flags = document.createElement("div"); flags.className = "radio-controls";
      const broadcast = check("Broadcast SSID", original.broadcast === true); broadcast.input.disabled = original.broadcast === null; flags.append(broadcast.wrapper);
      const bands = [];
      for (const [key, label] of [["2.4ghz","2.4 GHz"],["5.0ghz","5 GHz"]]) {
        const band = check(label, original.bands.includes(key)); band.input.disabled = !original.bands_editable;
        flags.append(band.wrapper); bands.push({key, input:band.input});
      }
      box.append(flags); rows.append(box);
      state.rows.push({original, name, password, broadcast:broadcast.input, bands});
    }
    const radioContainer = $("radio-settings"); radioContainer.replaceChildren();
    for (const [band, label] of [["2.4ghz","2.4 GHz"],["5.0ghz","5 GHz"]]) {
      const box = document.createElement("fieldset"), legend = document.createElement("legend");
      legend.textContent = label + " radio"; box.append(legend);
      const enabled = wifi.radios[band];
      const c = check("Enable radio", enabled === true);
      c.input.disabled = typeof enabled !== "boolean";
      box.append(c.wrapper);
      if (!c.input.disabled) state.radios.push({band,value:enabled,input:c.input});
      const value = wifi.powers?.[band];
      const input = document.createElement("input");
      input.type = "number"; input.step = "1";
      const range = wifi.power_range;
      const hint = document.createElement("small");
      if (value === undefined || !range) {
        input.disabled = true; input.placeholder = "Unavailable";
        hint.textContent = "Transmit power not exposed by firmware.";
      } else {
        input.min = range.min; input.max = range.max;
        const current = Number.parseInt(value,10);
        if (current >= range.min && current <= range.max) input.value = current;
        else input.placeholder = "Keep current";
        hint.textContent = "Current: " + value + ". 10%, 25% and other nonstandard values are experimental.";
        state.powers.push({band,value:current,input});
      }
      const power = field("Transmit power (%)",input);
      power.className = "power-setting";
      box.append(power,hint);
      if (!input.disabled) {
        const presets = document.createElement("div"); presets.className = "power-presets";
        const reference = wifi.power_reference_options || [50,100];
        for (const value of wifi.power_options || []) {
          const preset = document.createElement("button");
          preset.type = "button"; preset.textContent = value + "%";
          if (!reference.includes(value)) preset.title = "Experimental power setting";
          preset.addEventListener("click", () => { input.value = value; });
          presets.append(preset);
        }
        box.append(presets);
      }
      radioContainer.append(box);
    }
    $("manage-controls").hidden = false; controls();
  }
  async function work(callback) {
    if (!state.enabled || state.busy) return;
    const id = state.id; state.busy = true; controls();
    try { await callback(id); }
    catch (error) { if (state.id === id) status(error.message); }
    finally { state.busy = false; controls(); }
  }
  $("load-wifi").addEventListener("click", () => work(async id => {
    status("Reading gateway Wi-Fi settings…");
    const wifi = await request(id,"wifi");
    if (state.id === id) { render(wifi); status("Gateway Wi-Fi settings loaded."); }
  }));
  $("wifi-form").addEventListener("submit", event => {
    event.preventDefault();
    if (!state.wifi || state.busy) return;
    const ssids = [];
    for (const row of state.rows) {
      const change = {index:row.original.index};
      if (row.name.value !== row.original.name) change.name = row.name.value;
      if (row.password.value && !row.password.disabled) change.password = row.password.value;
      if (!row.broadcast.disabled && row.broadcast.checked !== row.original.broadcast) change.broadcast = row.broadcast.checked;
      const bands = row.bands.filter(b => b.input.checked).map(b => b.key);
      if (row.original.bands_editable && bands.join() !== row.original.bands.join()) {
        if (!bands.length) { status("Select at least one band per SSID."); return; }
        change.bands = bands;
      }
      if (Object.keys(change).length > 1) ssids.push(change);
    }
    const radios = {};
    for (const r of state.radios) if (r.input.checked !== r.value) radios[r.band] = r.input.checked;
    const powers = {};
    for (const p of state.powers) {
      if (p.input.value !== "" && Number(p.input.value) !== p.value) {
        if (!p.input.checkValidity()) { p.input.reportValidity(); return; }
        powers[p.band] = Number(p.input.value);
      }
    }
    if (!ssids.length && !Object.keys(radios).length && !Object.keys(powers).length) { status("No Wi-Fi settings changed."); return; }
    const customPower = Object.values(powers).some(value => !(state.wifi.power_reference_options || [50,100]).includes(value));
    if (!window.confirm("Apply these Wi-Fi changes to your gateway? Wireless devices may disconnect. Use Ethernet to keep access." +
      (customPower ? " Transmit power other than 50% and 100% is experimental; your gateway may reject or ignore it." : ""))) return;
    const payload = {revision:state.wifi.revision, confirm:true, ssids, radios, powers};
    work(async id => {
      status("Sending settings and verifying gateway readback…");
      try {
        const result = await request(id,"wifi",payload);
        if (state.id === id) { render(result.wifi); status(result.status === "verified" ? "Wi-Fi changes verified on the gateway." : "No configuration changes necessary."); }
      } finally {
        for (const row of state.rows) row.password.value = "";
      }
    });
  });
  $("load-clients").addEventListener("click", () => work(async id => {
    status("Reading connected devices…");
    const response = await request(id,"clients");
    if (state.id !== id) return;
    const list = $("client-list"); list.replaceChildren();
    for (const item of response.clients) {
      const li = document.createElement("li");
      li.textContent = [item.name,item.ipv4,item.band,item.connected ? "Connected" : "Not connected"].filter(Boolean).join(" · ");
      list.append(li);
    }
    if (!response.clients.length) { const li = document.createElement("li"); li.textContent = "No devices returned."; list.append(li); }
    $("client-results").hidden = false; status("Connected devices loaded.");
  }));
  $("reboot-gateway").addEventListener("click", () => {
    if (!window.confirm("Reboot the gateway now? Internet service and Wi-Fi will be temporarily interrupted.")) return;
    work(async id => {
      status("Sending reboot request…");
      const response = await request(id,"reboot",{confirm:true,action:"reboot"});
      if (state.id === id) { clear(); status(response.message); }
    });
  });
  controls();
})();
