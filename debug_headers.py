import os
from google import genai
from google.genai import _api_client
from google.genai import types

orig = _api_client.HttpRequest.__init__

def patched(self, *a, **kw):
    orig(self, *a, **kw)
    print("HEADERS:")
    for k, v in self.headers.items():
        print(f"  {k!r}: {v!r}")

_api_client.HttpRequest.__init__ = patched

client = genai.Client(api_key=os.environ['GEMINI_API_KEY'])
client.models.generate_content(
    model='gemini-2.5-flash',
    contents=[types.Part.from_text(text='hi')]
)
