#!/usr/bin/env python3
"""Generate one image with the OpenAI Images API (stdlib only).

Used by .github/workflows/opencode.yml when a job sets image_prompt.
Requires OPENAI_API_KEY in env (GitHub secret — never an API input).
"""
import argparse, base64, json, os, sys, urllib.request, urllib.error

def main():
    p = argparse.ArgumentParser(description="Generate an image via OpenAI Images API")
    p.add_argument("--prompt", required=True)
    p.add_argument("--out", required=True, help="output PNG path")
    p.add_argument("--model", default=os.getenv("IMAGE_MODEL", "gpt-image-1"))
    p.add_argument("--size", default="1024x1024")
    a = p.parse_args()

    key = os.getenv("OPENAI_API_KEY", "")
    if not key:
        print("::error::OPENAI_API_KEY secret is not set — image generation skipped.", file=sys.stderr)
        return 2

    body = json.dumps({"model": a.model, "prompt": a.prompt, "size": a.size, "n": 1}).encode()
    req = urllib.request.Request(
        "https://api.openai.com/v1/images/generations", data=body,
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"})
    try:
        with urllib.request.urlopen(req, timeout=180) as r:
            data = json.load(r)
    except urllib.error.HTTPError as e:
        print(f"::error::image API HTTP {e.code}: {e.read().decode()[:300]}", file=sys.stderr)
        return 1

    item = data["data"][0]
    if "b64_json" in item:
        raw = base64.b64decode(item["b64_json"])
    else:  # url fallback (e.g. dall-e-3)
        with urllib.request.urlopen(item["url"], timeout=180) as r:
            raw = r.read()
    os.makedirs(os.path.dirname(os.path.abspath(a.out)), exist_ok=True)
    with open(a.out, "wb") as f:
        f.write(raw)
    print(f"wrote {a.out} ({len(raw)} bytes, model={a.model})")
    return 0

if __name__ == "__main__":
    sys.exit(main())
