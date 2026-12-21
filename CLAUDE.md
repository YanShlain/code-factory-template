# Working in this repo

- Load and follow the karpathy-guidelines skill for all coding work: state assumptions, ask
  instead of guessing, keep it simple, change only what the task needs, verify with tests.
- Building an application from a brief: use `/code-factory`. It asks the clarifying questions,
  waits for plan approval and runs the build; never skip its gate; test changes go through `cf-arbiter`.
- Any other task (an algorithm, a bug, a design question): clarify first, write the test before
  the code, and show the result of running it.
- The user is in an interview, often sharing the screen: keep answers short and plain, and say
  what you are about to do before long-running steps.
- Code or test changes to an app the factory built go through `/code-factory fix` (small) or
  `/code-factory followup` (a change in requirements); after work outside it, run `/code-factory rescan`.
- Never commit secrets. Don't open pull requests unless the user asks. Push only a factory job's
  feature branch when the job is done.
