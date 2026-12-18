r"""Quick check that the Groq key works:  .venv\Scripts\python check_groq.py
Tests the key, the command model (with a tool call) and lists the models your key can use."""
import json

import groq

from config import settings

if not settings.groq_api_key:
    raise SystemExit("GROQ_API_KEY is empty. Save your key with:  .venv\\Scripts\\python set_app_password.py")

client = groq.Groq(api_key=settings.groq_api_key, timeout=30)
try:
    models = sorted(m.id for m in client.models.list().data)
except groq.AuthenticationError:
    raise SystemExit("Groq rejected the key. Copy it again from https://console.groq.com/keys")
except groq.APIConnectionError as e:
    raise SystemExit(f"Couldn't reach Groq. Check your internet connection. ({e})")
print("Key OK. Models available:", ", ".join(models))

tool = {"type": "function", "function": {"name": "open_app", "description": "Open an app",
        "parameters": {"type": "object", "properties": {"name": {"type": "string"}}, "required": ["name"]}}}
try:
    r = client.chat.completions.create(model=settings.model, tools=[tool], tool_choice="auto", temperature=0,
                                       messages=[{"role": "user", "content": "open the calculator"}])
    calls = r.choices[0].message.tool_calls or []
    if calls:
        print(f"{settings.model}: tool use OK -> {calls[0].function.name}({json.loads(calls[0].function.arguments)})")
    else:
        print(f"{settings.model}: answered without a tool call: {r.choices[0].message.content!r}")
except groq.APIStatusError as e:
    print(f"{settings.model}: error {e.status_code}: {e.message}")
print("Voice model:", settings.transcribe_model, "(available)" if settings.transcribe_model in models else "(NOT in your list)")
