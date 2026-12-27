# Does an AI model pick the right tool?

`vetto pick` asks a model questions that you wrote, and compares the tool it picks with the one you said is right. It calls no tool. It is not in 0.3.0.

A scan cannot answer this. A tool can work perfectly and never be used, because its description sounds like the one next to it.

## Use it

1. Write what a person would really ask into `vetto.yaml`. Without any questions, `vetto pick` prints a block with the names of your tools to fill in.

   ```yaml
   target:
     mcp:
       command: python my_server.py
   pick:
     - ask: "Will it rain in Cairo tomorrow?"
       tool: get_forecast
     - ask: "Tell me a joke"
       tool: none              # no tool is right for this
   ```

2. Ask a model:

   ```bash
   vetto pick --model qwen3:4b                                       # in Ollama on this computer
   vetto pick --model claude-haiku-5-5                               # with ANTHROPIC_API_KEY
   vetto pick --model gpt-5                                          # with OPENAI_API_KEY
   vetto pick --model my-model --api https://models.example/v1 --key-env MY_KEY
   ```

Do not put the tool's name into the question. A person would not know it, and then the test is too easy.

## What it shows

Each question is asked three times (`--tries`), each time in a new conversation. The first tool in the reply counts. vetto shows how many questions were always right, mixed or always wrong, and for each one that went wrong, which tools were picked and what they say about themselves. A try without an answer, such as a busy API, is counted on its own and never as a wrong pick.

There is no percentage. A few questions are not a measurement.

## What leaves your computer

- To a model on this computer: nothing.
- To any other address: your questions, and the names, descriptions and inputs of all your tools. vetto names the address, says how often it will ask and roughly how much there is to read, and waits for a yes. Where nobody can answer, such as in CI, it needs `--yes`.
- The model and the address come from the command line only. A `vetto.yaml` that came with somebody else's folder cannot say where your key goes.
- The key goes into the header of the request. vetto does not print it, and does not send it over `http://` to another computer.
- Asking a model of a company costs what that company charges. The whole tool list goes out with every question.

## What it does not tell you

- It is always a note. It is not part of `vetto scan`, writes no report file and never fails a job. The exit code is 0 when the model answered, whatever it picked.
- The result is about this model today. Another one, or the same one tomorrow, may pick another tool.
- A small model on your computer often answers by itself instead of using a tool. Before you change a description because of it, ask a second model.
- The model sees only your question and your tools. In a real app it also has the app's own instructions, a longer conversation and the tools of other servers.
- Only the name of the tool is compared, not the arguments, and only the first step of a task.
