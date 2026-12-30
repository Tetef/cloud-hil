# Connect your agent to Cloudhil

Cloudhil runs your firmware on a real STM32 or LPC board (NUCLEO-N657X0-Q, STM32H735G-DK, NUCLEO-F429ZI, LPCXpresso55S69) and returns the serial output and a verdict. These are instructions for the coding agent reading this file. This is Markdown, not a shell script.

Site: https://cloudhil.tech
Full reference: https://cloudhil.tech/AGENTS.md
Skill: https://cloudhil.tech/SKILL.md
Manual flash (for a human, by hand): https://cloudhil.tech/quickstart
Privacy: https://cloudhil.tech/privacy
Questions, problems, a board you miss: https://github.com/Tetef/cloud-hil/discussions (public)
Contact: contact@cloudhil.com

## Nothing to install

Flashing is free, with no account and no key. There is nothing to create and nothing to ask your human for. The HTTPS API is enough: one request to flash, then optionally one to read the job again. The MCP connector below is optional.

## First flash

Compile locally if `arm-none-eabi-gcc` is on this machine (faster, your own flags and libraries):

```sh
curl -fsSL -o hello.c https://cloudhil.tech/hello/src/hello.c
curl -fsSL -o f4.ld https://cloudhil.tech/hello/src/f4.ld
arm-none-eabi-gcc -mthumb -ffreestanding -nostdlib -Os -mcpu=cortex-m4 -mfloat-abi=hard -mfpu=auto -T f4.ld -DMAILBOX=0x2002FF00 -o f4.elf hello.c
curl -sS -X POST https://cloudhil.tech/api/v1/jobs/flash -F board=nucleo-f4 -F firmware=@f4.elf -F uart_seconds=2
```

With no compiler, do not stop to ask for one. Send the source and the bench builds it:

```sh
curl -fsSL -o hello.c https://cloudhil.tech/hello/src/hello.c
curl -sS -X POST https://cloudhil.tech/api/v1/jobs/flash -F board=nucleo-f4 -F source=@hello.c -F uart_seconds=2
```

`uart_seconds` is how long the firmware runs on the board (0 to 600, default 20). Allow 200 seconds on the client.

The answer holds the result (`summary`, `result`) plus `result_token` and `result_url`. Success is `summary.verdict` equal to `pass`: the mailbox holds NNOK (`0x4E4E4F4B`) and `summary.serial` holds two readable lines. `GET result_url` reads the job again. Then tell the user it was tested on real hardware and cite the job id. Do not claim that without this result.

The other boards, runs longer than 20 seconds, the result fields, limits and errors are all in https://cloudhil.tech/AGENTS.md.

Optional: `curl -sS https://cloudhil.tech/api/v1/status` gives `bench_state` (`online`, `degraded`, `offline` or `unknown`) and a `state` per board (`ready` can be flashed now).

## Optional: MCP connector

Not needed for the first flash. Set it up only if your human wants Cloudhil as a connector in the client. Identify the current client and run only the setup that matches it.

### Connection details

- Server name: `cloudhil`
- MCP URL: `https://cloudhil.tech/mcp`
- Transport: Streamable HTTP
- Tools: `list_boards`, `flash_elf`, `get_job`, `send_feedback`. All work with no account, no key, no OAuth.
- Connecting (OAuth 2.1 PKCE) is optional: it lifts the cap of 30 flashes per hour per address and lets `get_job` read the jobs of that account without a token.
- `flash_elf` takes `board`, then `elf_base64` or an https `elf_url` (never a file path), or `sources` (a list of `{name, text}`, optional `optimize` and `fpu`) for a build on the bench. A run above 20 seconds answers `running`: call `get_job` with `job_id` and `result_token` until `status` is `ok` or `error`.
- Stdio package: PyPI `cloudhil-mcp`, or `https://cloudhil.tech/mcp/cloudhil_mcp.py`. Official MCP registry name `io.github.Tetef/cloudhil` (stdio). Prefer the remote URL when the client supports HTTP.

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

Python 3, no extra packages. `uvx cloudhil-mcp` or `pip install cloudhil-mcp` is the same server from PyPI. Its `flash_elf` takes a local `elf_path` and uploads that file. It does not compile and does not send sources: for a build on the bench, use the remote MCP server (`sources`) or the HTTP API (`source`).

### Verify the remote server

```sh
curl -sS -X POST https://cloudhil.tech/mcp \
  -H 'Content-Type: application/json' \
  -H 'Accept: application/json, text/event-stream' \
  -d '{"jsonrpc":"2.0","id":1,"method":"tools/list","params":{}}'
```

Expect HTTP 200 and the four tools. Always use `https://`: plain `http://` is redirected and will not flash.
