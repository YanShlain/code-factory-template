# Checklist: CLI (a command-line tool)

## Intake questions

- What are the commands, arguments and options, and their defaults?
- Where does input come from (arguments, files, stdin) and where does output go (stdout, files)?
- What exit codes mean what?
- What happens to an existing output file: overwrite, refuse, or ask?
- Must it handle very large inputs (stream instead of loading all into memory)?

## Input variants

- Missing, unknown, repeated or conflicting options.
- Paths: relative, absolute, with spaces, non-ASCII, missing, a folder instead of a file, no
  permission.
- File content: empty, huge, wrong encoding, a BOM, Windows vs Unix line endings, no final newline.
- Numbers given as text, negative, zero, huge.
- Input from a pipe instead of a terminal.

## Paths

- Success; usage error (bad arguments); input error (bad file); runtime error.
- Interrupted (Ctrl+C) mid-work: no half-written output.
- Timeouts, if it calls a network service: connect and read.
