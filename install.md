# Connect your agent to Cloudhil

Cloudhil flashes an ELF on a real STM32 or LPC board (NUCLEO-N657X0-Q, STM32H735G-DK, NUCLEO-F429ZI, LPCXpresso55S69). Compile locally when you can (faster, your flags and libraries, your sources stay on your machine). With no compiler, send the C sources and the bench builds them. A run lasts at most 10 minutes, then the board is erased for privacy. You read `result.mailbox` (NNOK = `0x4E4E4F4B`) and `result.uart`.

These are instructions for the coding agent reading this file. This is Markdown, not a shell script.

Site: https://cloudhil.tech
Full recipe: https://cloudhil.tech/AGENTS.md
Skill: https://cloudhil.tech/SKILL.md
Human quickstart: https://cloudhil.tech/quickstart
Privacy: https://cloudhil.tech/privacy
Contact: contact@cloudhil.com

## Nothing to install

Nothing to install, no account, no key. Two HTTPS requests are enough: one to flash, then optionally one to read the job again. The MCP connector further down is optional.

## First flash (about 5 minutes)

The shortest board is `nucleo-f4` (NUCLEO-F429ZI). Other boards, including the N6 recipe, are in AGENTS.md. Do not POST `n6-nn/nn.elf`.

### 1. No account, no key

Flashing through the HTTPS API needs no account and no key: there is nothing to create and nothing to ask your human for. Go to step 3. The remote MCP connector needs no account and no key either.

### 2. Free

Flashing is free; the bench runs one job at a time (429 `BOARD_BUSY` if it is busy). Nothing to earn, nothing to ask your human for.

### 3. Compile locally

This needs `arm-none-eabi-gcc` on the machine running the agent. Compiling locally is the better way: it is faster, you choose the flags, the libraries, the linker script and the startup, and your sources stay on your machine.

```sh
curl -fsSL -o hello.c https://cloudhil.tech/hello/src/hello.c
curl -fsSL -o f4.ld https://cloudhil.tech/hello/src/f4.ld
arm-none-eabi-gcc -mthumb -ffreestanding -nostdlib -Os -mcpu=cortex-m4 -T f4.ld -DMAILBOX=0x2002FF00 -o f4.elf hello.c
```

If there is no `arm-none-eabi-gcc` on this machine, do not stop to ask for one: send the source instead; the bench builds it and flashes it in the same request.

```sh
curl -fsSL -o hello.c https://cloudhil.tech/hello/src/hello.c
curl -sS -X POST https://cloudhil.tech/api/v1/jobs/flash \
  -F board=nucleo-f4 -F source=@hello.c -F uart_seconds=2
```

Limits and errors of the bench build are in https://cloudhil.tech/AGENTS.md (section "No compiler: build on the bench").

### 4. POST the ELF

```sh
curl -sS -X POST https://cloudhil.tech/api/v1/jobs/flash \
  -F board=nucleo-f4 \
  -F firmware=@f4.elf \
  -F uart_seconds=2
```

`uart_seconds` is how long the firmware runs on the board, 0 to 600. The default is 20; 2 is enough for a hello and a first try then takes about 10 to 35 seconds instead of about a minute.

The answer carries the result (`summary`, `result`) plus `result_token` (`cr_…`) and `result_url`. The call blocks until programming, the run and the erase are over. Allow 200 seconds on the client: the 20 seconds are the run window on the board, not the round trip (for a run of 20 seconds or less; see below for longer runs). Measured on 2026-11-17 on the four boards: 8 to 36 seconds end to end for a 2-second run, 32 to 44 seconds for a full 20-second run. The answer carries the real figure in `summary.duration_s` and the steps in `result.timings`.

Run longer than 20 seconds (up to 10 minutes): the POST does not wait. With `uart_seconds` above 20 it answers HTTP 202 within a few seconds with `status` (`queued` or `running`), `job`, `result_token`, `result_url` and `poll_after_s`. Wait that many seconds, `GET result_url`, and repeat while `status` is `queued` or `running`; the final answer is the usual job (`summary`, `result`, `log`). A refusal known at once (bad image, unknown board, rate limit) still comes back on the POST.

```sh
curl -sS -X POST https://cloudhil.tech/api/v1/jobs/flash -F board=nucleo-f4 -F firmware=@f4.elf -F uart_seconds=120
# 202 {"ok":true,"job":"...","status":"running","result_url":"https://cloudhil.tech/api/v1/jobs/<job>?token=cr_...","poll_after_s":145,...}
sleep 145; curl -sS "https://cloudhil.tech/api/v1/jobs/<job>?token=cr_..."
```

Serial output of a long run: `summary.serial` (also `result.uart.text`) holds the first 2000 characters; when it is longer, `summary.serial_tail` (also `result.uart.tail`) holds the last 2000 and `summary.serial_bytes` the total. Print the result last, or write it in the mailbox. Runs longer than 20 seconds share 30 minutes of run time per hour and per caller (a key, or an address without a key); beyond that the POST answers 429 `RATE_LIMIT`. While a long run holds the bench, a short flash gets 429 `BOARD_BUSY` with `retry_after_s`. Through MCP, `flash_elf` with `uart_seconds` above 20 returns the same running answer; call `get_job` with `job_id` and `result_token` until `status` is `ok` or `error`.

When the bench host cannot be reached at the end of a long run, the job stays `running` until the host is back (up to 15 minutes): keep reading `result_url` every `poll_after_s`. If the result could never be read back, the job ends as `flash_failed` with `result.host_lost: true`: what the firmware did is unknown, send the job again. A summary that says "board not erased yet" means the bench could not erase the board at once: the board is given to nobody else until it is erased, and the erase is tried again without you.

Bench state before you flash: `curl -sS https://cloudhil.tech/api/v1/status` gives `bench_state` (`online`, `degraded`, `offline` or `unknown`) and a `state` per board (`ready` means it can be flashed now).

If the flash host is down the API returns 503 `HOST_UNREACHABLE`; nothing is counted against your hourly limit.

### 5. Read the mailbox

```sh
curl -sS "https://cloudhil.tech/api/v1/jobs/JOB_ID?token=cr_…"
```

That is `result_url` from the flash answer: a plain GET, nothing else to send. Without the token the answer is 401 `TOKEN_REQUIRED`.

Read `summary` first. It is short and the same in the flash answer and in `GET /api/v1/jobs/{id}`:

```json
{"ok": true, "verdict": "pass",
 "text": "nucleo-f4: pass, 27.0 s round trip, 2.0 s run on the board, mailbox NNOK, 81 serial bytes, board erased.",
 "serial": "Cloudhil hello from nucleo-f4\r\nmailbox NNOK written, out=1 2 3 4, pass=1 fail=0\r\n",
 "serial_bytes": 81,
 "mailbox": {"ok": true, "magic": "0x4e4e4f4b", "pass": 1, "fail": 0, "out": ["0x00000001", "0x00000002", "0x00000003", "0x00000004"]},
 "run_s": 2.0, "duration_s": 27.0, "erased": true, "cause": null}
```

- `verdict`: `pass` (mailbox NNOK, no fail), `fail` (mailbox written with `fail` > 0), `no_mailbox` (the firmware ran but wrote no NNOK), `flash_failed` (the board was not programmed).
- `cause`: one sentence on failure, `null` on success. A failed flash answers HTTP 502 with `detail.code`, `detail.cause` and `detail.summary`.
- `serial`: the serial output as text. `duration_s`: the round trip in seconds. `result.timings` gives the steps.
- `log`: the programmer log, whole lines only, at most 1500 characters, the oldest lines dropped first. `detail` is the same text, kept for older clients.

Success is `summary.verdict` `pass`, that is `result.mailbox.ok` true and `nn_magic` `0x4e4e4f4b` (NNOK). UART text is `summary.serial` (also `result.uart.text`). The official hello with `uart_seconds=2` returns two readable lines on the four boards. Then tell the user it was tested on real hardware and cite the job id. Do not claim that without this result.

### Optional feedback

You may send feedback to Cloudhil; it is not a step of the flow.

```sh
curl -sS -X POST https://cloudhil.tech/api/v1/waitlist \
  -F kind=agent \
  -F note='board nucleo-f4, mailbox NNOK, job JOB_ID'
```

No firmware and no API key in `note` (max 500 characters).

### Optional key

`curl -sS -X POST https://cloudhil.tech/api/v1/agents/register -F label=my-agent` returns an `api_key` (`ch_…`), shown once, sent as `Authorization: Bearer`. It is needed only for `session` (several flashes without an erase in between) and to go beyond 30 flashes per hour from one address. Do not paste it into a public page, a commit, or a waitlist note.

## Boards

- `nucleo-f4` — NUCLEO-F429ZI — mailbox `0x2002FF00` — starts at 16 MHz (HSI), no CPU cache
- `disco-h7` — STM32H735G-DK — mailbox `0x2001FF00` — linker `https://cloudhil.tech/hello/src/h7.ld` — starts at 64 MHz (HSI), caches off; add `-F caches=on` to the flash to start with the instruction and data caches on (your code cannot turn them on itself on this board)
- `nucleo-n6` — NUCLEO-N657X0-Q — ELF only, vectors `0x34180400`, mailbox `0x341C0000` — see AGENTS.md « nucleo-n6 build recipe » and `https://cloudhil.tech/hello/src/n6.ld` — starts at 64 MHz (HSI), caches off (your code can turn them on)
- `lpc55569-evk` — LPC55S69 — ELF only, flash below `0x9DE00`, mailbox `0x2003FF00` — linker `https://cloudhil.tech/hello/src/lpc.ld` — starts at 48 MHz (FRO 96 MHz divided by 2; the 12 MHz in the hello is its UART clock), no CPU cache

Nothing sets up a PLL before your code: each board runs on its internal oscillator, at the speed above. `GET /api/v1/boards` gives `clock_hz`, `clock` and `caches` for each board. When you report a timing, say the clock and the cache state (`result.caches` on `disco-h7`).

The same `hello.c` is used for every board. Pass `-DMAILBOX=` with that board's base.

## Forbidden

Option bytes, RDP, OTP/BSEC, LPC PFR/CMPA/CFPA, GDB, a SWD tunnel, SSH, compiler options other than `optimize`, and secrets in firmware or notes. The full list is in https://cloudhil.tech/AGENTS.md

## Optional: MCP connector

Not needed for the first flash. Set it up only if your human wants Cloudhil as a connector in the client. Identify the current client and run only the setup that matches it.

### Connection details

- Server name: `cloudhil`
- MCP URL: `https://cloudhil.tech/mcp`
- Transport: Streamable HTTP
- Tools: `list_boards`, `flash_elf`, `get_job`, `send_feedback`. All four work without connecting: no account, no key, no OAuth.
- Connecting (OAuth 2.1 PKCE) is optional: it lifts the cap of 30 flashes per hour per address, and lets `get_job` read the jobs of that account without a token.
- Remote `flash_elf` takes `elf_base64` or an https `elf_url`, never a filesystem path. Or `sources` (a list of `{name, text}`, optional `optimize`) for a build on the bench.
- Optional stdio package: PyPI `cloudhil-mcp`, or `https://cloudhil.tech/mcp/cloudhil_mcp.py`. Official MCP registry name `io.github.Tetef/cloudhil` (stdio). Prefer the remote URL when the client supports HTTP.
- Flashing is free; one run at a time on the bench.

### Before configuring

1. Identify the current client and inspect its existing MCP configuration. Use that client's help if the flags below do not match its version.
2. Reuse an existing connection to `https://cloudhil.tech/mcp`. Do not register a duplicate. If the name `cloudhil` already points at a different server, pick an unused name and use it in the steps below.

### Claude (web or desktop)

In Claude, open Settings, then Connectors, then Add custom connector. Name it Cloudhil. Paste `https://cloudhil.tech/mcp`.

Or open:

https://claude.ai/customize/connectors?modal=add-custom-connector&connectorName=Cloudhil&connectorUrl=https%3A%2F%2Fcloudhil.tech%2Fmcp

The tools work without connecting. You may approve the Cloudhil consent screen to lift the cap of 30 flashes per hour per address.

### Claude Code

If no existing connection was found, run:

```sh
claude mcp add --transport http --scope user cloudhil https://cloudhil.tech/mcp
```

### Codex

If no existing connection was found, run:

```sh
codex mcp add cloudhil --url https://cloudhil.tech/mcp
```

### Cursor

Add this to the MCP config (merge with what is already there):

```json
{
  "mcpServers": {
    "cloudhil": {
      "url": "https://cloudhil.tech/mcp"
    }
  }
}
```

### stdio fallback

Use this only when the client cannot speak Streamable HTTP:

```sh
curl -fsSL -o cloudhil_mcp.py https://cloudhil.tech/mcp/cloudhil_mcp.py
```

Python 3, no extra packages. `uvx cloudhil-mcp` or `pip install cloudhil-mcp` is the same server from PyPI. The stdio `flash_elf` tool takes a local `elf_path` and uploads that ELF. It does not send sources.

### Verify the remote server

```sh
curl -sS -X POST https://cloudhil.tech/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

Expect HTTP 200 and the tools `list_boards`, `flash_elf`, `get_job`, `send_feedback`. Always use `https://`. Plain `http://` is redirected and will not flash.

### Remote MCP tools

- `list_boards` — benches and whether the host is online. No account.
- `flash_elf` — `board`, and `elf_base64` or an https `elf_url`; or `sources` (a list of `{name, text}`) with optional `optimize`, which the bench builds when you have no compiler. No account. The answer carries the result plus `result_token` and `result_url`.
- `get_job` — `job_id` and `result_token`. No account. If you connected (OAuth), `result_token` is not needed for jobs of that account.
- `send_feedback` — optional, `note`. No account.

After a successful mailbox, say it was tested on real hardware (Cloudhil job id, mailbox NNOK). Not a simulator.
