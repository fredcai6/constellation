"""Use one step of the interpreter the way a person does, at a terminal.

Generated tests call `answers(step, lines)`: it starts `STEP=<step> ./run`
on a terminal, waits for the `user> ` prompt, types each line in turn and
returns what the program printed back for each, with the terminal's echo of
the typed line removed. `None` for a line means the program had stopped or
gave no new prompt in time, so every later line is `None` too.
"""
import os, pathlib, pty, re, select, signal, time

ROOT = pathlib.Path(__file__).resolve().parents[1]
PROMPT = b"user> "


def _read_until_prompt(fd, seconds):
    buf, end = b"", time.time() + seconds
    while time.time() < end:
        if select.select([fd], [], [], 0.05)[0]:
            try:
                chunk = os.read(fd, 65536)
            except OSError:
                return None
            if not chunk:
                return None
            buf += chunk
            if buf.endswith(PROMPT):
                return buf[:-len(PROMPT)]
    return None


def answers(step, lines, first=10, each=5):
    pid, fd = pty.fork()
    if pid == 0:
        os.chdir(ROOT)
        os.execvpe("./run", ["./run"], {**os.environ, "STEP": step, "TERM": "dumb"})
    out = []
    try:
        alive = _read_until_prompt(fd, first) is not None
        for line in lines:
            if not alive:
                out.append(None)
                continue
            os.write(fd, line.encode() + b"\n")
            got = _read_until_prompt(fd, each)
            if got is None:
                alive = False
                out.append(None)
                continue
            text = got.decode(errors="replace").replace("\r\n", "\n")
            if text.startswith(line + "\n"):          # the terminal's echo of what was typed
                text = text[len(line) + 1:]
            out.append(text.rstrip("\n"))
        return out
    finally:
        try:
            os.kill(pid, signal.SIGKILL)
            os.waitpid(pid, 0)
            os.close(fd)
        except OSError:
            pass


def matches(expected, got):
    if got is None:
        return False
    m = re.fullmatch(r"/(.*)/", expected)
    if m:
        return re.search(m.group(1), got) is not None
    return got.strip() == expected.replace("\\n", "\n").strip()
