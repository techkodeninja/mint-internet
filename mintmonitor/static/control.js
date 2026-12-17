"use strict";
(() => {
  const $ = id => document.getElementById(id);
  let selected = null, persistence = false, gatewayAuth = false, serverBusy = false, diagnosticsBusy = false, cellBusy = false, gatewayBusy = false;
  let speedDirty = false, speedSetupBusy = false;
  const transferBytes = 8 * 1024 * 1024;
  function text(id,value) { $(id).textContent = value; }
  function buttons() {
    $("run-server-speed").disabled = !selected?.speed_enabled || selected?.speed_running || serverBusy;
    $("save-speed-settings").disabled = !selected || speedSetupBusy || selected.speed_running;
    $("run-diagnostics").disabled = !selected || diagnosticsBusy;
    $("load-cell").disabled = !selected?.management_enabled || cellBusy;
    $("save-gateway-password").disabled = !persistence || !selected?.management_available || selected?.gateway_login || gatewayBusy;
    $("disable-management").disabled = !persistence || !selected?.management_enabled || selected?.gateway_login || gatewayBusy;
  }
  document.addEventListener("mint-connection", e => {
    const changed = selected?.id !== e.detail.id;
    selected = e.detail;
    if (changed) {
      for (const id of ["diagnostic-results","cell-results"]) $(id).replaceChildren();
      for (const id of ["diagnostic-status","cell-status","gateway-credential-status"]) text(id,"");
      $("gateway-password").value = "";
    }
    if (selected.ddns_enabled) { const status=selected.ddns_status; text("ddns-status",status ? (status.ok?"Last DDNS synchronization succeeded":"Last DDNS synchronization failed") + " · " + new Date(status.ts*1000).toLocaleString() : "Awaiting first DDNS synchronization"); } else text("ddns-status","Dynamic DNS not configured.");
    $("gateway-credential-form").hidden = !!selected.gateway_login;
    text("gateway-credential-note",selected.gateway_login ? "Gateway management uses your sign-in credentials. Change your password on the gateway." : selected.management_available
      ? selected.name + " · " + (selected.management_enabled ? "Management enabled" : "Connect using the gateway admin password")
      : "Gateway management is unavailable for this connection.");
    if (!serverBusy) {
      const result=selected.speed;
      const metrics=result?.provider==="ookla" && result.latency_ms!=null ? "Last Ookla test · Latency "+result.latency_ms+" ms"+(result.jitter_ms!=null?" · Jitter "+result.jitter_ms+" ms":"") : "";
      text("server-speed-status",selected.speed_running ? "Running…" : result?.error || (selected.speed_enabled ? metrics || "Ready for a test" : "Enable a provider in Settings."));
    }
    text("server-speed-provider",selected.speed_provider === "ookla" ? "Ookla Speedtest" : selected.speed_provider === "iperf3" ? "iperf3 throughput" : "Internet speed test");
    const planned=selected.speed_next;
    text("server-speed-schedule",selected.speed_running ? "Test in progress" : !selected.speed_automatic ? "Automatic testing off" :
      planned ? (planned*1000 <= Date.now() ? "Due when online" : "Next scheduled: " + new Date(planned*1000).toLocaleString()) : "Setup required");
    if (changed) { speedDirty = false; text("speed-setup-status",""); }
    if (!speedDirty && !speedSetupBusy) renderSpeedSettings();
    buttons();
  });
  async function json(path,body) {
    const options = body === undefined ? {cache:"no-store",headers:{"X-Mint-Session":"required"}} : {method:"POST",headers:{"Content-Type":"application/json","X-Mint-Action":"confirmed","X-Mint-Session":"required"},body:JSON.stringify(body),cache:"no-store"};
    const response = await fetch("/api/v1/"+path,options);
    if (response.status === 401) { location.replace("/login"); throw new Error("Session expired."); }
    const value = await response.json();
    if (!response.ok) throw new Error(value.error || "Request failed");
    return value;
  }
  const endpoint = (cid,resource) => "connections/"+encodeURIComponent(cid)+"/"+resource;
  function speedIntervals(value) {
    const provider = $("speed-provider").value;
    const options = [[300,"5 minutes"],[900,"15 minutes"],[1800,"30 minutes"],[3600,"1 hour"],[7200,"2 hours"],[14400,"4 hours"],[21600,"6 hours"],[43200,"12 hours"],[86400,"24 hours"]];
    const min = provider === "ookla" ? 3600 : 300;
    const allowed = options.filter(([seconds]) => seconds >= min);
    if (Number.isInteger(value) && value >= min && value <= 86400 && !allowed.some(([seconds]) => seconds === value)) {
      allowed.push([value, value + " seconds (custom)"]); allowed.sort((a,b)=>a[0]-b[0]);
    }
    const select = $("speed-interval"); select.replaceChildren();
    for (const [seconds,label] of allowed) select.add(new Option(label, seconds));
    select.value = String(value >= min && value <= 86400 ? value : (provider==="ookla"?21600:3600));
  }
  function speedFields() {
    const provider=$("speed-provider").value;
    $("speed-ookla-consent").hidden = provider !== "ookla";
    $("speed-auto").disabled = provider === "off";
    $("speed-interval").disabled = provider === "off" || !$("speed-auto").checked;
    text("save-speed-settings",provider==="ookla" && !selected?.speed_ookla_ready ? "Set up Ookla and save" : "Save speed test settings");
  }
  function renderSpeedSettings() {
    if (!selected) return;
    $("speed-provider").disabled=false;
    $("speed-provider").querySelector('option[value="iperf3"]').disabled=!selected.speed_iperf_available;
    $("speed-provider").querySelector('option[value="ookla"]').disabled=!selected.speed_ookla_available && selected.speed_provider!=="ookla";
    $("speed-provider").value=selected.speed_provider || "off";
    $("speed-auto").checked=!!selected.speed_automatic;
    $("speed-accept").checked=!!selected.speed_ookla_accepted;
    speedIntervals(selected.speed_interval || 3600);
    text("speed-setup-note",selected.name + " · " + (selected.speed_ookla_ready ? "Ookla CLI ready" : selected.speed_ookla_available ? "One-click Ookla setup available" : "Automatic Ookla setup unavailable on this platform"));
    speedFields();
  }
  $("speed-provider").addEventListener("change",()=>{
    speedDirty=true;
    speedIntervals($("speed-provider").value==="ookla" ? 21600 : 3600);
    if ($("speed-provider").value==="off") $("speed-auto").checked=false;
    speedFields();
  });
  $("speed-auto").addEventListener("change",()=>{speedDirty=true;speedFields();});
  $("speed-interval").addEventListener("change",()=>{speedDirty=true;});
  $("speed-accept").addEventListener("change",()=>{speedDirty=true;});
  $("speed-settings-form").addEventListener("submit",async e=>{
    e.preventDefault();
    if (!selected || speedSetupBusy) return;
    const cid=selected.id, provider=$("speed-provider").value;
    const accepted=$("speed-accept").checked;
    if (provider==="ookla" && !accepted) {text("speed-setup-status","Review and accept Ookla's terms first.");return;}
    const payload={provider,automatic:$("speed-auto").checked,interval:Number($("speed-interval").value),accept_ookla:accepted,confirm:true};
    if (!window.confirm(provider==="ookla" ? "Save Ookla settings and download the official CLI if needed? Automatic tests may use substantial internet data." : "Save these speed test settings?")) return;
    speedSetupBusy=true;buttons();text("speed-setup-status",provider==="ookla"?"Preparing official Speedtest CLI…":"Saving settings…");
    for (const id of ["speed-provider","speed-auto","speed-interval","speed-accept"]) $(id).disabled=true;
    try {
      const result=await json(endpoint(cid,"speed-settings"),payload);
      if(selected?.id===cid){selected={...selected,...result};speedDirty=false;text("speed-setup-status","Speed test settings saved.");}
    } catch(error) {if(selected?.id===cid)text("speed-setup-status",error.message);}
    finally {
      speedSetupBusy=false;
      for (const id of ["speed-provider","speed-auto","speed-interval","speed-accept"]) $(id).disabled=false;
      if(!speedDirty)renderSpeedSettings();else speedFields();
      buttons();
      refresh();
    }
  });
  async function setup() {
    try {
      const info = await json("settings");
      persistence=info.persistence_enabled;
      gatewayAuth=info.auth_mode==="gateway";
      $("admin-form").hidden=gatewayAuth;
      text("setup-status",gatewayAuth ? "Signed in using your gateway admin password. No separate dashboard password is needed." : info.setup_required ? "First-run setup: choose a permanent dashboard password." : "Credentials are saved privately on the monitor. Existing passwords are never shown.");
      $("save-dashboard-password").disabled=!persistence || gatewayAuth;
      if(info.setup_required)location.hash="settings";
    } catch(error) { text("setup-status",error.message); }
    buttons();
  }
  $("admin-form").addEventListener("submit",async e=>{
    e.preventDefault();
    if(gatewayAuth)return;
    const password=$("dashboard-password").value;
    if(password!==$("dashboard-confirm").value){text("setup-status","Passwords do not match.");return;}
    if(!window.confirm("Save the new dashboard password? You will need to sign in again."))return;
    $("save-dashboard-password").disabled=true;
    try {
      const value=await json("settings",{password,confirm:true});
      text("setup-status",value.message);
      location.replace("/login");
    } catch(error){text("setup-status",error.message);}
    finally{$("dashboard-password").value="";$("dashboard-confirm").value="";$("save-dashboard-password").disabled=!persistence || gatewayAuth;}
  });
  async function gatewayCredentials(password) {
    if(!selected || selected.gateway_login)return;
    const cid=selected.id;gatewayBusy=true;buttons();
    text("gateway-credential-status",password ? "Checking gateway credentials…" : "Disabling management…");
    try {
      const result=await json(endpoint(cid,"credentials"),{password,confirm:true});
      if(selected?.id===cid){
        selected={...selected,management_enabled:result.management_enabled};
        text("gateway-credential-status",result.management_enabled ? "Credentials verified and saved." : "Management disabled.");
        document.dispatchEvent(new CustomEvent("mint-connection",{detail:selected}));
      }
    } catch(error){if(selected?.id===cid)text("gateway-credential-status",error.message);}
    finally{gatewayBusy=false;$("gateway-password").value="";buttons();}
  }
  $("gateway-credential-form").addEventListener("submit",e=>{
    e.preventDefault();gatewayCredentials($("gateway-password").value);
  });
  $("disable-management").addEventListener("click",()=>{
    if(window.confirm("Disable stored gateway management credentials?"))gatewayCredentials("");
  });
  $("run-server-speed").addEventListener("click",async()=>{
    if(!selected || !window.confirm(selected.speed_provider==="ookla" ? "Run an Ookla internet speed test? This may transfer substantial data." : "Run a bounded upload/download test to the configured iperf3 server?"))return;
    const cid=selected.id;serverBusy=true;buttons();text("server-speed-status","Starting speed test…");
    try {
      await json(endpoint(cid,"speed-test"),{confirm:true});
      for(let i=0;i<60;i++){
        await new Promise(resolve=>setTimeout(resolve,2000));
        const state=await json(endpoint(cid,"status"));
        if(!state.speed_running){
          if(selected?.id===cid){
            const result=state.speed || {};
            text("server-speed-status",result.error || ("Download: "+(result.download_mbps??"—")+" Mbps · Upload: "+(result.upload_mbps??"—")+" Mbps" + (result.latency_ms!=null?" · Latency: "+result.latency_ms+" ms":"") + (result.jitter_ms!=null?" · Jitter: "+result.jitter_ms+" ms":"")));
            selected=state;refresh();
          }
          return;
        }
      }
      text("server-speed-status","Test still running. Check the speed history shortly.");
    } catch(error){text("server-speed-status",error.message);}
    finally{serverBusy=false;buttons();}
  });
  $("run-browser-speed").addEventListener("click",async()=>{
    if(!window.confirm("Transfer 8 MiB in each direction between this browser and the monitor? This is not necessarily an ISP test."))return;
    const button=$("run-browser-speed");button.disabled=true;
    const transfer = async (path,options,read) => {
      const controller=new AbortController(),timer=setTimeout(()=>controller.abort(),45000);
      try {
        const start=performance.now();
        const response=await fetch(path,{...options,headers:{...options.headers,"X-Mint-Session":"required"},signal:controller.signal,cache:"no-store"});
        if(response.status===401){location.replace("/login");throw new Error("Session expired.");}
        if(!response.ok)throw new Error("Transfer failed ("+response.status+")");
        const size=await read(response);
        if(size!==transferBytes)throw new Error("Unexpected transfer size");
        return (size*8/(performance.now()-start)/1000).toFixed(2);
      } finally{clearTimeout(timer);}
    };
    try {
      text("browser-speed-status","Testing download…");
      const down=await transfer("/api/v1/browser-speed/download",{headers:{"X-Mint-Action":"confirmed"}},async res=>(await res.arrayBuffer()).byteLength);
      text("browser-speed-status","Download "+down+" Mbps · testing upload…");
      const payload=new Uint8Array(transferBytes);
      for(let i=0;i<payload.length;i+=65536)crypto.getRandomValues(payload.subarray(i,i+65536));
      const up=await transfer("/api/v1/browser-speed/upload",{method:"POST",headers:{"Content-Type":"application/octet-stream","X-Mint-Action":"confirmed"},body:payload},async res=>(await res.json()).bytes);
      text("browser-speed-status","Browser ↔ monitor · Download "+down+" Mbps · Upload "+up+" Mbps");
    } catch(error){text("browser-speed-status",error.message);}
    finally{button.disabled=false;}
  });
  function metrics(parent,values) {
    parent.replaceChildren();
    for(const [name,value] of Object.entries(values)){
      const div=document.createElement("div"),dt=document.createElement("dt"),dd=document.createElement("dd");
      dt.textContent=name;dd.textContent=Array.isArray(value)?value.join(", "):value??"Unavailable";div.append(dt,dd);parent.append(div);
    }
  }
  $("run-diagnostics").addEventListener("click",async()=>{
    if(!selected)return;const cid=selected.id;diagnosticsBusy=true;buttons();text("diagnostic-status","Checking configured targets…");
    try{
      const result=await json(endpoint(cid,"diagnostics"),{confirm:true});
      if(selected?.id!==cid)return;
      metrics($("diagnostic-results"),{"Ping target":result.target,"Latency (ms)":result.latency_ms,"Packet loss (%)":result.packet_loss_percent,"RTT variation (ms)":result.rtt_variation_ms,"Public IPv4":result.public_ip,"DNS host":result.dns_host,"Resolved IPv4":result.resolved_ipv4,"Elapsed (s)":result.duration_seconds});
      text("diagnostic-status","Complete. DNS uses the monitor's system resolver.");
    }catch(error){text("diagnostic-status",error.message);}
    finally{diagnosticsBusy=false;buttons();}
  });
  $("load-cell").addEventListener("click",async()=>{
    if(!selected)return;const cid=selected.id;cellBusy=true;buttons();text("cell-status","Reading serving-cell telemetry…");
    try {
      const data=await json(endpoint(cid,"cell"));if(selected?.id!==cid)return;
      const container=$("cell-results");container.replaceChildren();
      for(const [radio,values] of Object.entries(data.cells)){
        const panel=document.createElement("article");panel.className="panel";
        const h=document.createElement("h3");h.textContent=radio.toUpperCase();
        const dl=document.createElement("dl");dl.className="metrics";metrics(dl,values);panel.append(h,dl);container.append(panel);
      }
      text("cell-status","Serving cellular details loaded; these are not neighboring cells.");
    }catch(error){text("cell-status",error.message);}
    finally{cellBusy=false;buttons();}
  });
  $("logout-button").addEventListener("click",async()=>{
    const button=$("logout-button");button.disabled=true;text("logout-status","");
    try {
      await json("auth/logout",{});
      location.replace("/login");
    } catch(error) {text("logout-status",error.message);button.disabled=false;}
  });
  const themeButton=$("toggle-theme");
  function theme(value){document.documentElement.dataset.theme=value;themeButton.textContent=value==="light"?"Use dark theme":"Use light theme";}
  try{theme(localStorage.getItem("mint-theme")==="light"?"light":"dark");}catch{theme("dark");}
  themeButton.addEventListener("click",()=>{
    const next=document.documentElement.dataset.theme==="light"?"dark":"light";theme(next);
    try{localStorage.setItem("mint-theme",next);}catch{}
    renderCharts();refresh();
  });
  setup();buttons();
})();
