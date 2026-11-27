"""Step 5: network reachability of LLM APIs from the server, without API keys.

For each endpoint: DNS, TCP connect, TLS handshake, HTTP status of an unauthenticated
request and its error text. Expected: an auth error (401/403/400), not a network error.
Resolved addresses are counted, not recorded.
"""

import json
import socket
import subprocess

from lib import stamp, write_json

ENDPOINTS = {
    "gemini": "https://generativelanguage.googleapis.com/v1beta/models",
    "groq": "https://api.groq.com/openai/v1/models",
}
CURL_FMT = json.dumps({k: "%{" + k + "}" for k in (
    "time_namelookup", "time_connect", "time_appconnect", "time_starttransfer",
    "time_total", "http_code", "ssl_verify_result", "http_version")})


def check(name: str, url: str, tries: int = 3) -> dict:
    host = url.split("/")[2]
    try:
        addrs = {a[4][0] for a in socket.getaddrinfo(host, 443, proto=socket.IPPROTO_TCP)}
        dns = {"resolved": True, "addresses": len(addrs)}
    except socket.gaierror as e:
        return {"name": name, "host": host, "resolved": False, "error": str(e)}
    runs = []
    body = ""
    for _ in range(tries):
        p = subprocess.run(["curl", "-sS", "-o", "/dev/stdout", "-w", "\n" + CURL_FMT,
                            "--max-time", "15", url], capture_output=True, text=True)
        if p.returncode != 0:
            runs.append({"curl_error": p.stderr.strip()})
            continue
        body, metrics = p.stdout.rsplit("\n", 1)
        runs.append(json.loads(metrics))
    ok = [r for r in runs if "http_code" in r]
    ms = lambda k: round(sorted(float(r[k]) for r in ok)[len(ok) // 2] * 1000) if ok else None  # noqa: E731
    try:
        err = json.loads(body).get("error", {})
        message = err.get("message", "") if isinstance(err, dict) else str(err)
    except ValueError:
        message = body[:200]
    return {"name": name, "host": host, **dns, "tries": tries,
            "http_codes": [r.get("http_code") for r in runs],
            "curl_errors": [r["curl_error"] for r in runs if "curl_error" in r],
            "tls_verify_ok": all(r.get("ssl_verify_result") == "0" for r in ok),
            "http_version": ok[0]["http_version"] if ok else None,
            "median_dns_ms": ms("time_namelookup"), "median_tcp_ms": ms("time_connect"),
            "median_tls_done_ms": ms("time_appconnect"),
            "median_first_byte_ms": ms("time_starttransfer"),
            "median_total_ms": ms("time_total"), "error_message": message[:200]}


def main() -> None:
    import argparse

    ap = argparse.ArgumentParser()
    ap.add_argument("--tag", default="run1")
    tag = ap.parse_args().tag
    res = {"tag": tag, "date": stamp(), "checks": [check(n, u) for n, u in ENDPOINTS.items()]}
    print(json.dumps(res, ensure_ascii=False, indent=1))
    write_json(f"llm-network-{tag}.json", res)


if __name__ == "__main__":
    main()
