# pbix-toolkit

**English** · [Русский](README.ru.md)

Connects an LLM to the model open in **Power BI Desktop** (the Report Server edition and the regular one): read the
model, run DAX queries, time them, see column sizes (VertiPaq), check best practices, read visuals from the file,
and (with a flag) edit measures.

Windows only, `localhost` only. When Desktop opens a file it starts a local Analysis Services engine on a random
port; the tool finds it by itself, the same way DAX Studio and Tabular Editor do.

## Build

```powershell
cd src
dotnet publish -c Release -o ..\publish
```

Needs the .NET 10 SDK. The result is a single self-contained `pbix-toolkit.exe`; .NET does not need to be installed
on the analyst's PC.

## Configuration

Copy `pbix-toolkit.example.json` to `pbix-toolkit.json` next to the exe or into `%APPDATA%\pbix-toolkit\`. You can
also copy a ready-made file from the hub's **.pbix toolkit** page, where you create a personal token.

Any OpenAI-compatible API works: the hub LLM gateway (recommended), vLLM, Ollama, LM Studio, LiteLLM, or a cloud
provider. The model must support tool calling (function calling).

The environment variables `PBIX_TOOLKIT_LLM_URL`, `PBIX_TOOLKIT_LLM_KEY` and `PBIX_TOOLKIT_LLM_MODEL` override the
file.

## Commands

| Command | What it does |
|---|---|
| `pbix-toolkit list` | Open files, ports, Desktop version |
| `pbix-toolkit chat` | A console chat with the LLM; the LLM calls the tools itself |
| `pbix-toolkit mcp` | An MCP server (stdio) for Claude Desktop, VS Code, Cursor and other clients |
| `pbix-toolkit check` | Best-practice check of the model, as JSON |
| `pbix-toolkit tools` | Which tools the LLM gets with the current flags |

Flags: `--allow-write` (allow editing measures), `--metadata-only` (never send data rows to the LLM),
`--max-rows N`.

## Tools

| Tool | What it does | Changes the model |
|---|---|---|
| `list_instances`, `connect` | Find open files and pick one | no |
| `get_model_overview` | Tables, columns, measures with DAX, relationships, roles, Power Query sources | no |
| `run_dax` | A DAX query, first N rows (disabled with `--metadata-only`) | no |
| `time_dax` | A cold run (with a cleared cache) and warm runs of a query | no |
| `validate_dax` | Validate a measure expression without saving | no |
| `vertipaq_stats` | Table and column sizes, cardinality | no |
| `best_practice_check` | Bidirectional relationships, many-to-many, auto date/time, Double, calculated columns, IFERROR, FILTER over a table, division with `/`, formats | no |
| `report_layout` | Pages and visuals from the .pbix (classic Layout and PBIR): type, title, fields | no |
| `upsert_measure`, `delete_measure` | Create, change or delete a measure. Before a change the DAX is validated and the model is backed up to `%LOCALAPPDATA%\pbix-toolkit\backups` | **yes**, only with `--allow-write` |

Measure changes show up in the open Desktop at once. **You save the file yourself** (Ctrl+S).

Desktop does not allow changing visuals from outside while the file is open. The LLM sees which fields the visuals
use and gives specific instructions, and creates the measures they need.

## Connecting MCP clients

Claude Desktop (`%APPDATA%\Claude\claude_desktop_config.json`):

```json
{
  "mcpServers": {
    "pbix": { "command": "C:\\Tools\\pbix-toolkit\\pbix-toolkit.exe", "args": ["mcp"] }
  }
}
```

VS Code (`.vscode/mcp.json`) or Cursor:

```json
{
  "servers": {
    "pbix": { "type": "stdio", "command": "C:\\Tools\\pbix-toolkit\\pbix-toolkit.exe", "args": ["mcp", "--allow-write"] }
  }
}
```

## Example prompts

* "Find measures that take more than a second on the Sales page and suggest how to speed them up."
* "What bloats the model? Suggest which columns to remove or change the type of."
* "Create Revenue YoY and YoY % measures with the right format."
* "Check the model against best practices and explain the three most important findings."
* "Which visual works best for sales share by region, and how should I set it up?"

## Security

* `localhost` only, no inbound connections.
* Read-only by default. Only measures can be edited, with validation and a backup.
* `--metadata-only`: the LLM gets only the model structure, no data rows.
* Through the hub LLM gateway the provider key never reaches the PC, and every request is audited.
