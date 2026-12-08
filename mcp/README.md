# cloudhil-mcp

MCP stdio server for [Cloudhil](https://cloudhil.tech): flash an STM32 / LPC ELF on real boards (NUCLEO-N657X0-Q, STM32H735G-DK, NUCLEO-F429ZI, LPCXpresso55569). This stdio server sends a local ELF: compile it on your machine. The remote server below can also build C sources on the bench (`sources` argument of `flash_elf`), for a machine with no compiler.

<!-- mcp-name: io.github.Tetef/cloudhil -->

## Install

```bash
pip install cloudhil-mcp
```

Or without installing globally:

```bash
uvx cloudhil-mcp
```

Remote Streamable HTTP (Claude custom connector / directory): https://cloudhil.tech/mcp . Its four tools (`list_boards`, `flash_elf`, `get_job`, `send_feedback`) work without connecting: no account, no key, no OAuth. `flash_elf` answers with the result plus `result_token` and `result_url`; `get_job` takes `job_id` and `result_token`. Connecting (OAuth) is optional: it lifts the cap of 30 flashes per hour per address, and lets `get_job` read the jobs of that account without a token.

Agent self-onboard: https://cloudhil.tech/install.md — first flash: https://cloudhil.tech/quickstart

The stdio file is also served at https://cloudhil.tech/mcp/cloudhil_mcp.py (Python 3, no pip).

## Cursor / Claude

```json
{
  "mcpServers": {
    "cloudhil": {
      "command": "cloudhil-mcp",
      "env": {
        "CLOUDHIL_URL": "https://cloudhil.tech"
      }
    }
  }
}
```

`CLOUDHIL_API_KEY` is optional: `flash_elf` works without a key. `register_agent` gives one, needed only for sessions and to go beyond 30 flashes per hour from one address; then pass it or set the env var. Recipe: https://cloudhil.tech/AGENTS.md

## Tools

- `list_boards` — benches, no auth
- `register_agent` — optional; Bearer shown once
- `flash_elf` — local ELF path, free (one run at a time on the bench), mailbox NNOK + UART, a run of at most 10 minutes then erase; a run up to 20 s answers in under a minute, a longer one answers at once with `status` `running`, then read it with `get_job`
- `get_job` — job JSON; pass `result_token` from the flash answer
- `send_feedback` — optional; waitlist `kind=agent`

## License

MIT
