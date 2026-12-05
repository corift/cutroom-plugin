# Cutroom by Corift

Claude Code plugin for editing talking-head videos. You record. Claude cuts, captions, and renders. You review each version at [cutroom.so](https://cutroom.so) and pin notes to the exact second.

This folder is the plugin source in the Cutroom app repository. The marketplace Claude Code installs is published from here to [github.com/corift/cutroom-plugin](https://github.com/corift/cutroom-plugin).

## Install

```bash
claude plugin marketplace add corift/cutroom-plugin
claude plugin install cutroom@cutroom
```

Then start Claude Code, run `/mcp`, sign in to **cutroom**, and ask Claude to "set up Cutroom". Setup installs ffmpeg and a Python environment, signs you in, and creates a `~/Cutroom` folder.

The plugin connects to the Cutroom MCP server at `https://cutroom.so/api/mcp`.

## Update

Cutroom checks for a new version when a session starts and installs it in the background. Restart Claude Code to use it. To update by hand:

```bash
claude plugin marketplace update cutroom
claude plugin update cutroom@cutroom
```

Set `CUTROOM_AUTO_UPDATE=0` to turn the automatic check off.

## License

MIT. See [LICENSE](LICENSE).
