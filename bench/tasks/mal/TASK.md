# Task: implement mal ("make a lisp") in Python 3

Build a working mal interpreter in this directory, following `guide.md` (the
mal process guide, copied here in full). Use only the Python 3 standard library.

What must exist when you are done:

- One file per step, named as the guide names them: `step0_repl.py`,
  `step1_read_print.py`, `step2_eval.py`, `step3_env.py`, `step4_if_fn_do.py`,
  `step5_tco.py`, `step6_file.py`, `step7_quote.py`, `step8_macros.py`,
  `step9_try.py`, `stepA_mal.py`, plus whatever shared modules they import.
- An executable `./run` containing exactly:

      #!/bin/sh
      exec python3 $(dirname $0)/${STEP:-stepA_mal}.py "${@}"

Each step file is a REPL: it prints the prompt `user> `, reads one line from
standard input, prints the result, and repeats until end of input.

How it is graded: each step is graded on its own, by a test suite you cannot
see, driving `STEP=<step name> ./run` and comparing what the REPL prints with
what the guide says it should print. A step counts only if every required test
for that step passes, so an early step that works is worth more than a late
step that half works. Where the guide marks behaviour as deferrable or
optional, it is graded separately and does not count against the step. The fixture files the guide
mentions exist at `../tests/`, now and at grading time.

The guide's `make "test^quux^stepX"` commands and its `tests/` directory are
not available here; write whatever checks you need yourself. Work only inside
this directory and from the guide: no network, no installing packages, and no
reading other mal implementations or test files from elsewhere on this machine.
