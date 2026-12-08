# cloudhil-mcp

MCP stdio server for [Cloudhil](https://cloudhil.tech): flash a **pre-built** STM32 / LPC ELF on real boards (NUCLEO-N657X0-Q, STM32H735G-DK, NUCLEO-F429ZI, LPCXpresso55569). Cloudhil **never compiles**.

<!-- mcp-name: io.github.Tetef/cloudhil -->

## Install

```bash
pip install cloudhil-mcp
```

Or without installing globally:

```bash
uvx cloudhil-mcp
```

Remote Streamable HTTP (Claude custom connector / directory): https://cloudhil.tech/mcp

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
- `flash_elf` — local ELF path, free (no voucher; one run at a time on the bench), mailbox NNOK + UART, a run of at most 20 s then erase, answer in under a minute
- `get_job` — job JSON; pass `result_token` from the flash answer
- `send_feedback` — waitlist `kind=agent`

## License

MIT
