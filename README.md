# perp-desk

A multi-agent perp trading desk on Lighter: analysts propose, a plain-code risk gate can say no, orders go to the venue with stops resting on it, and a web app with a chat copilot runs it. Paper, testnet or mainnet and a free or paid model are switched by settings.

Work in progress. Setup, results and evidence land here as phases complete.

## Develop

```
cd api && uv sync && uv run desk migrate && uv run pytest -q
```
