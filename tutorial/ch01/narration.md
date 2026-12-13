# Chapter 1: install and check (narration)

About 1 minute. No model is called in this chapter.

## Scene 1: install, then ask hx what's wrong
*`pipx install ...` (shown, not run), `hx --version`, `hx doctor`.*
> hx is one `pipx install`. Then `hx doctor` checks everything a session needs:
> Python, the install, your key, settings, trust, the sandbox, Docker, MCP
> servers and storage. Here it finds no API key, and it prints the exact fix.
> It never prints a key. Docker is off on this machine, so hx says it will use
> the macOS sandbox instead.

## Scene 2: settings, with where each came from
*`hx config list`, `hx config set model ...`, `hx config get model`.*
> `hx config list` shows every setting and the file it came from. `set` saves a
> value for new sessions; a running session switches with `/model`.

## Scene 3: everything else
*`hx --help`.*
> `hx --help` lists every flag; the rest of this series shows them in use.
