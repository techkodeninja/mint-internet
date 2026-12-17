"use strict";
(() => {
  const $ = id => document.getElementById(id);
  try { document.documentElement.dataset.theme=localStorage.getItem("mint-theme")==="light"?"light":"dark"; } catch {}
  const form=$("login-form"), button=$("login-submit"), password=$("login-password"), status=$("login-status");
  form.addEventListener("submit", async event => {
    event.preventDefault();
    if (button.disabled) return;
    button.disabled=true;button.textContent="Signing in…";status.hidden=true;
    try {
      const response=await fetch("/api/v1/auth/login",{
        method:"POST",credentials:"same-origin",cache:"no-store",
        headers:{"Content-Type":"application/json","X-Mint-Action":"confirmed"},
        body:JSON.stringify({username:$("login-username").value,password:password.value})
      });
      const result=await response.json();
      if (!response.ok) throw new Error(result.error || "Could not sign in.");
      // Check that the browser stored the session cookie before navigating.
      // This prevents a redirect loop if Secure cookies are used over HTTP.
      const check=await fetch("/api/v1/settings",{cache:"no-store",credentials:"same-origin",headers:{"X-Mint-Session":"required"}});
      if (!check.ok) throw new Error("The browser could not establish a session. Check cookie settings and use HTTPS if required.");
      location.replace("/");
    } catch(error) {
      status.textContent=error.message || "Could not sign in. Try again.";
      status.hidden=false;
      password.value="";password.focus();
    } finally { button.disabled=false;button.textContent="Sign in"; }
  });
})();
