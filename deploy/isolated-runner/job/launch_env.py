#!/usr/bin/env python3
"""exec a command with an environment read from stdin (JSON), so run secrets never appear in
argv, `ps` output or a file the candidate's user could read later. Usage:
    launch_env.py [--cwd DIR] -- CMD [ARGS...]   (env JSON on stdin)
"""
import json
import os
import sys


def main():
    argv = sys.argv[1:]
    cwd = None
    if argv[:1] == ["--cwd"]:
        cwd, argv = argv[1], argv[2:]
    if argv[:1] != ["--"] or len(argv) < 2:
        sys.exit("usage: launch_env.py [--cwd DIR] -- CMD [ARGS...]")
    env = json.loads(sys.stdin.read())
    if not isinstance(env, dict) or not all(isinstance(k, str) and isinstance(v, str) for k, v in env.items()):
        sys.exit("launch_env.py: the environment must be a JSON object of strings")
    fd = os.open(os.devnull, os.O_RDONLY)
    os.dup2(fd, 0)
    if cwd:
        os.chdir(cwd)
    os.execvpe(argv[1], argv[1:], env)


if __name__ == "__main__":
    main()
