// Exercise the login form without a browser or external dependencies.
"use strict";
const assert=require("node:assert/strict"),fs=require("node:fs"),vm=require("node:vm");
const html=fs.readFileSync("mintmonitor/static/login.html","utf8");
const css=fs.readFileSync("mintmonitor/static/style.css","utf8");
// The dashboard body has a sidebar grid. The login body must explicitly
// override it with a full-viewport flex layout, on all viewport widths.
assert.match(html,/<body class="login-page">/);
const loginStyle=css.match(/body\.login-page\{([^}]+)\}/)[1];
for (const property of ["display:flex","justify-content:center","align-items:center","grid-template-columns:none"]) {
  assert.ok(loginStyle.includes(property),"Login layout is missing "+property);
}
const elements=Object.fromEntries([...html.matchAll(/id="([^"]+)"/g)].map(match=>[match[1],{
  value:"",hidden:false,disabled:false,textContent:"",listeners:{},
  addEventListener(kind,fn){this.listeners[kind]=fn;},focus(){}
}]));
const $=id=>{assert.ok(elements[id],"Missing element "+id);return elements[id];};
const responses=[],requests=[],navigations=[];
vm.runInNewContext(fs.readFileSync("mintmonitor/static/login.js","utf8"),{
  document:{getElementById:$,documentElement:{dataset:{}}},
  localStorage:{getItem:()=>null},location:{replace:path=>navigations.push(path)},
  fetch:async(path,options)=>{requests.push({path,options});const r=responses.shift();assert.ok(r,"Unexpected request");return {ok:r.ok,json:async()=>r.json};},
});
async function submit() {
  $("login-username").value="admin";$("login-password").value="test-password";
  await $("login-form").listeners.submit({preventDefault(){}});
}
(async()=>{
  responses.push({ok:false,json:{error:"Incorrect username or password."}});
  await submit();assert.equal($("login-status").hidden,false);assert.match($("login-status").textContent,/incorrect/i);
  assert.equal($("login-password").value,"");assert.equal(navigations.length,0);
  responses.push({ok:true,json:{status:"signed_in"}},{ok:false});
  await submit();assert.match($("login-status").textContent,/could not establish a session/i);assert.equal(navigations.length,0);
  responses.push({ok:true,json:{status:"signed_in"}},{ok:true});
  await submit();assert.deepEqual(navigations,["/"]);
  assert.equal(requests[0].path,"/api/v1/auth/login");
  assert.equal(requests[0].options.headers["X-Mint-Action"],"confirmed");
  assert.equal(JSON.parse(requests[0].options.body).password,"test-password");
  assert.equal(requests.at(-1).options.headers["X-Mint-Session"],"required");
  console.log("Login form interaction test passed");
})().catch(error=>{console.error(error);process.exitCode=1;});
