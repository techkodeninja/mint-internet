// Exercise the settings flow without a browser dependency or a live speed test.
"use strict";
const assert = require("node:assert/strict");
const fs = require("node:fs");
const vm = require("node:vm");
const html = fs.readFileSync("mintmonitor/static/index.html","utf8");
class Element {
  constructor(value="") { this.value=value;this.checked=false;this.disabled=false;this.hidden=false;this.textContent="";this.listeners={};this.options=[];this.namedOptions={}; }
  addEventListener(type,callback){this.listeners[type]=callback;}
  replaceChildren(){this.options=[];this.value="";}
  add(option){this.options.push(option);if(this.options.length===1)this.value=String(option.value);}
  querySelector(selector){return this.namedOptions[selector] ||= new Element();}
  trigger(type){return this.listeners[type]({preventDefault(){}});}
}
const elements=Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(match=>[match[1],new Element()]));
const $=id=>{assert.ok(elements[id],"Missing HTML element "+id);return elements[id];};
const listeners={};
const document={
  getElementById:$,addEventListener:(kind,callback)=>listeners[kind]=callback,
  documentElement:{dataset:{}}
};
const requests=[];
const current={id:"mint",name:"Mint Home Internet",speed_provider:"off",speed_enabled:false,
  speed_automatic:false,speed_interval:3600,speed_iperf_available:false,speed_ookla_available:true,speed_ookla_ready:false};
const fetch=async(path,options)=>{
  requests.push({path,options});
  let data={persistence_enabled:true,auth_mode:"gateway"};
  if(path.endsWith("/speed-settings")){
    const body=JSON.parse(options.body);
    data={status:"saved",speed_provider:body.provider,speed_automatic:body.automatic,
      speed_interval:body.interval,speed_ookla_accepted:body.accept_ookla,speed_ookla_ready:true,speed_enabled:true};
  }
  return {ok:true,json:async()=>data};
};
vm.runInNewContext(fs.readFileSync("mintmonitor/static/control.js","utf8"),{
  document,fetch,Option:class{constructor(label,value){this.label=label;this.value=String(value);}},
  window:{confirm:()=>true},localStorage:{getItem:()=>null,setItem(){}},location:{},refresh(){},renderCharts(){},
  Date,Number,console
});
(async()=>{
  await new Promise(resolve=>setImmediate(resolve));
  listeners["mint-connection"]({detail:{...current,gateway_login:true,management_enabled:true,management_available:true}});
  assert.equal($("gateway-credential-form").hidden,true);
  assert.equal($("save-gateway-password").disabled,true);
  assert.equal($("admin-form").hidden,true);
  $("speed-provider").value="ookla";$("speed-provider").trigger("change");
  assert.equal($("speed-interval").value,"21600");
  assert.equal($("speed-ookla-consent").hidden,false);
  $("speed-auto").checked=true;$("speed-auto").trigger("change");
  await $("speed-settings-form").trigger("submit");
  assert.equal(requests.filter(r=>r.path.endsWith("/speed-settings")).length,0);
  assert.match($("speed-setup-status").textContent,/accept/i);
  $("speed-accept").checked=true;$("speed-accept").trigger("change");
  $("speed-interval").value="43200";$("speed-interval").trigger("change");
  // An unrelated auto-refresh must not overwrite unsaved settings.
  listeners["mint-connection"]({detail:current});
  assert.equal($("speed-interval").value,"43200");
  await $("speed-settings-form").trigger("submit");
  const request=requests.find(r=>r.path.endsWith("/speed-settings"));
  assert.deepEqual(JSON.parse(request.options.body),{provider:"ookla",automatic:true,interval:43200,accept_ookla:true,confirm:true});
  assert.equal(request.options.headers["X-Mint-Action"],"confirmed");
  assert.match($("speed-setup-status").textContent,/saved/i);
  assert.equal($("speed-provider").value,"ookla");
  console.log("Speed settings UI interaction test passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
