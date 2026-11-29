from abc import ABC, abstractmethod

MAX_HIST = 12  # mensagens lembradas além da persona (cabe no ctx)


class LLM(ABC):

    @abstractmethod
    def gerar(self, mensagens: list[dict], max_tokens: int=256) -> str: ...


class LlamaCpp(LLM):
    """Para arquivos .gguf."""

    def __init__(self, caminho: str, ctx: int=4096):
        from llama_cpp import Llama
        self.m = Llama(model_path=caminho, n_ctx=ctx, verbose=False)

    def gerar(self, mensagens, max_tokens=256):
        r = self.m.create_chat_completion(messages=mensagens, max_tokens=max_tokens)
        return r["choices"][0]["message"]["content"]


class Assistente:

    def __init__(self, llm: LLM, persona: str="Você é um assistente prestativo. Responda em português, de forma curta."):
        self.llm = llm
        self.hist = [{"role": "system", "content": persona}]

    def __call__(self, texto: str) -> str:
        self.hist.append({"role": "user", "content": texto})
        resposta = self.llm.gerar(self.hist)
        self.hist.append({"role": "assistant", "content": resposta})
        del self.hist[1:-MAX_HIST]
        return resposta
