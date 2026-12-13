# mitmdump-devtest

[日本語](README.ja.md) · English · [中文](README.md)

A fault-injection proxy for development testing. It is standard `mitmdump` plus one addon: requests that match your YAML rules get timeouts, 4xx/5xx, disconnects, slow responses, broken JSON and other errors, so you can check how the caller retries and handles errors. Requests that match no rule are forwarded unchanged.

- Works as a reverse proxy (point the client's base URL at the proxy port) and as a forward proxy (set `HTTP_PROXY` on the client); one config can run several at once.
- Rules compose: rule list → rule → sequence of steps. Common matches, faults and combinations are presets you reference with `use:`.
- Web UI: start and stop proxies, create a rule from a request in one step, see live what was injected into each request, check the current round, read logs.
- mitmdump logs go to files only, rotated every 10 MB, 10 files kept.
- The UI is in Japanese by default. Switch to English or 中文 at the top right; the choice is kept in your browser.

## Run with Docker

You need Docker or OrbStack running.

```bash
mkdir -p data
docker compose up --build
```

Open <http://127.0.0.1:8000>. Data (rules, configs, logs, the mitmproxy CA) lives in `./data`. The UI and the proxy port range 18000–18099 bind to the host's 127.0.0.1 only.

The container runs as UID 1000, so create `data` yourself first (otherwise Docker on Linux creates it as root and the container can't write to it). On Linux, if your UID isn't 1000, also run `sudo chown 1000 data`. macOS doesn't need this.

## Try an example first

The Requests page has an "Examples: follow one to see it work" panel with 3 scenarios you can apply in one click. Each one goes: "Use this example" → "Save rule and start this round" → run the curl shown on the page → compare with "You should see". The round panel shows expected and actual for each request; finish with "Check this round".

**No service of your own needed: the built-in demo.** Open <http://127.0.0.1:8000> and click "Try the local demo". The demo proxy's upstream is a mock orders API built into the UI, `GET /demo/orders`, so nothing goes to the internet. Instead of curl you can also click "Send a test request" to send one request at a time.

**Through the proxy to a real service: httpbin.org.** On the Proxies page click "New proxy" → "Change the Base URL (reverse proxy)" → enter `https://httpbin.org` → "Create" → "Start". The examples on the Requests page are set up for `/get` (the container needs internet access). For your own service, replace `/get` with a real path.

The commands below assume proxy port 18001; the commands on the page already have your port and path filled in.

| Example | Command | You should see |
| --- | --- | --- |
| Retry: 503 twice, then pass through | `for i in 1 2 3; do curl -sS -o /dev/null -w "%{http_code}\n" http://127.0.0.1:18001/get; done` | `503`, `503`, `200` |
| Slow response: wait 3 seconds before forwarding, every time | `for i in 1 2 3; do curl -sS -o /dev/null -w "%{http_code} %{time_total}s\n" http://127.0.0.1:18001/get; done` | each line `200 3.0…s` |
| Timeout, then pass through: the 1st request hangs 5 seconds and is dropped | `for i in 1 2; do curl -sS -o /dev/null --max-time 15 -w "%{http_code} %{time_total}s\n" http://127.0.0.1:18001/get; done` | 1st: after about 5 seconds curl reports `Empty reply from server` and prints `000 5.0…s`; 2nd: `200` |

After applying, you can change the numbers in the sentence, for example 503 to 429 or 2 times to 3. Save again and the round starts over.

## Use it with your own client

1. On the **Proxies** page: "New proxy" → "Change the Base URL (reverse proxy)" → your real service's address → "Create" → "Start" on that row.
2. Point your client's base URL at the address on that row (for example `http://127.0.0.1:18001`) and send one request.
3. On the **Requests** page click "Create rule from request" on that row, pick a fault and how many times, then "Save rule and start this round".
4. Send again from your client. The "Injected" column shows what happened to each request; "Check this round" tells you whether it passed.

More complex rules are edited with the form on the **Rules** page.

## Documentation

The detailed docs are in Chinese for now.

- [Usage](docs/usage.md)
- [Rule reference](docs/rules.md)
- [Connecting clients](docs/clients.md)
- [Development notes](docs/development.md)

For development testing only. The proxy sees and logs every request that passes through it; don't put production traffic through it.
