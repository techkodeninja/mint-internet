"""Explicitly configured, IPv4-only No-IP/Cloudflare DDNS; no arbitrary URLs."""
import base64
import ipaddress
import json
import os
import re
import time
from urllib.parse import urlencode
from urllib.request import Request,build_opener,HTTPRedirectHandler

class DDNSFailure(Exception): pass

class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self,*args,**kwargs): return None

def parse_ddns(value):
    if value is None:return None
    if not isinstance(value,dict) or value.get("provider") not in ("noip","cloudflare"):
        raise ValueError("DDNS provider must be noip or cloudflare")
    hostname=value.get("hostname","")
    if not isinstance(hostname,str) or not re.fullmatch(r"(?=.{1,253}$)[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?(?:\.[A-Za-z0-9](?:[A-Za-z0-9-]*[A-Za-z0-9])?)+",hostname):
        raise ValueError("DDNS hostname must be a fully qualified DNS name")
    result={"provider":value["provider"],"hostname":hostname.lower()}
    if result["provider"]=="cloudflare":
        for key in ("zone_id","record_id"):
            if not isinstance(value.get(key),str) or not re.fullmatch(r"[0-9a-fA-F]{32}",value[key]):
                raise ValueError("Cloudflare DDNS requires 32-character zone and record IDs")
            result[key]=value[key]
    return result

def request(url,headers,method="GET",body=None):
    req=Request(url,headers={"User-Agent":"MintInternet/0.2 (+https://github.com/techkodeninja/mint-internet)",**headers},
                method=method,data=json.dumps(body).encode() if body is not None else None)
    with build_opener(NoRedirect()).open(req,timeout=8) as response:
        data=response.read(65537)
        if len(data)>65536:raise DDNSFailure("Provider response too large")
        return data.decode("utf-8")

def update(connection,ip):
    config=connection.ddns
    if not config or not ipaddress.IPv4Address(ip).is_global:raise DDNSFailure("Global IPv4 and config required")
    key=connection.id.upper().replace("-","_")
    if config["provider"]=="noip":
        username=os.environ.get("MINT_DDNS_USERNAME_"+key)
        password=os.environ.get("MINT_DDNS_PASSWORD_"+key)
        if not username or not password:raise DDNSFailure("No-IP DDNS key required")
        encoded=base64.b64encode(f"{username}:{password}".encode()).decode()
        data=request("https://dynupdate.no-ip.com/nic/update?"+urlencode({"hostname":config["hostname"],"myip":ip}),
                     {"Authorization":"Basic "+encoded})
        if data.strip().split() not in (["good",ip],["nochg",ip]):raise DDNSFailure("No-IP update rejected")
    else:
        token=os.environ.get("MINT_DDNS_TOKEN_"+key)
        if not token:raise DDNSFailure("Cloudflare DNS token required")
        endpoint=f"https://api.cloudflare.com/client/v4/zones/{config['zone_id']}/dns_records/{config['record_id']}"
        headers={"Authorization":"Bearer "+token,"Content-Type":"application/json"}
        before=json.loads(request(endpoint,headers))
        record=before.get("result") or {}
        if before.get("success") is not True or record.get("type")!="A" or record.get("name","").lower()!=config["hostname"]:
            raise DDNSFailure("Cloudflare record did not match configured A record")
        if record.get("content")!=ip:
            after=json.loads(request(endpoint,headers,"PATCH",{"content":ip}))
            if after.get("success") is not True or (after.get("result") or {}).get("content")!=ip:
                raise DDNSFailure("Cloudflare update was not verified")

def synchronize(storage,connection,ip):
    if not connection.ddns or not ip:return
    target=json.dumps(connection.ddns,sort_keys=True)
    last=storage.ddns(connection.id,target)
    if last and ((last["ok"] and last["ip"]==ip) or time.time()-last["ts"]<(300 if last["ok"] else 3600)):
        return
    try:
        update(connection,ip)
    except Exception:
        storage.record_ddns(connection.id,target,ip,False)
        storage.event(connection.id,"ddns_failed","Dynamic DNS update failed. Check configuration; retry delayed for one hour.")
        return
    storage.record_ddns(connection.id,target,ip,True)
    storage.event(connection.id,"ddns_updated","Dynamic DNS record synchronized.")
