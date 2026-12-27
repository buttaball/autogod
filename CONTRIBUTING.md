# Contributing

Bug reports help the most, especially from models and machines I don't have.

## Reporting a bug

Open an issue and include:

- what you typed, what happened, and what you expected
- the model and the server it runs on (llama.cpp, Ollama, vLLM...), and its context size
- your OS and terminal, and the version shown on the start screen

`/export` saves the chat as markdown. Read it before you paste it: it can hold your code and file paths.

## Changing the code

```
git clone https://github.com/buttaball/autogod
cd autogod
python -m venv .venv && . .venv/bin/activate      # Windows: .venv\Scripts\activate
pip install -e ".[dev]"
python -m pytest
```

- For anything big, open an issue first, so you don't spend a weekend on something that won't fit.
- One change per pull request, with a test that fails without it.
- Say what model you tried it on.

## Security

Found a way around the approval rules, or a way to reach something it shouldn't? Please don't open a public issue.
Use **Report a vulnerability** under the repo's Security tab.
