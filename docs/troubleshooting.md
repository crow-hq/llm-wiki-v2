# Troubleshooting

- **"no API key yet"**: open ⚙ on the page, or run `llmwiki2 setup` in the terminal.
- **Test connection fails**: the message is the provider's own, usually a wrong key or model name.
- **A PDF adds nothing**: it is a scan with no text layer; run OCR on it first.
- **Another folder for the wiki**: `llmwiki2 --bundle <folder>`. Settings live in `~/.config/llm-wiki/config.json`.
- **Windows blocks `llmwiki2.exe`** ("an application control policy has blocked this file", common on work PCs): run
  it through Python, which the policy lets through. Installed with pip: `python -m llmwiki2 setup`. With uv, in
  PowerShell: `& "$(uv tool dir)\llmwiki2\Scripts\python.exe" -m llmwiki2 setup`. Every command works this way
  (`-m llmwiki2 serve`, `-m llmwiki2 demo`), and `setup` connects Claude Code through that same Python.
