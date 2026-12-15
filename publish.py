#!/usr/bin/env python3
"""Make a signed update of Spektra Gallery AI.

  python3 publish.py keygen  KEYFILE
  python3 publish.py prepare --src app --out updates --version 1.3 --note "What changed" [--note ...]
  python3 publish.py sign    --key KEYFILE updates/pending.json        (prints the signature; run where the key is)
  python3 publish.py finish  --src app --out updates SIGNATURE

Then commit and push the repository: every copy of the app offers the update.
KEYFILE is secret. Never commit it. Anyone who has it can publish code your users' apps will run.
"""
import argparse, base64, hashlib, io, json, os, sys, zipfile
HERE = os.path.dirname(os.path.abspath(__file__))
SKIP = {"models", "__pycache__", ".git", ".venv", "vendor", "updates", "boot.py", "updater.py"}


def load_updater(src):
    import importlib.util
    spec = importlib.util.spec_from_file_location("updater", os.path.join(src, "updater.py"))
    m = importlib.util.module_from_spec(spec); spec.loader.exec_module(m); return m


def _enc(u, P):
    zi = pow(P[2], u._p - 2, u._p); x, y = P[0] * zi % u._p, P[1] * zi % u._p
    return (y | ((x & 1) << 255)).to_bytes(32, "little")


def _expand(seed):
    h = hashlib.sha512(seed).digest(); a = int.from_bytes(h[:32], "little")
    return (a & ((1 << 254) - 8)) | (1 << 254), h[32:]


def public(u, seed):
    return _enc(u, u._mul(_expand(seed)[0], u._B))


def sign(u, seed, msg):
    a, pre = _expand(seed); A = public(u, seed)
    r = int.from_bytes(hashlib.sha512(pre + msg).digest(), "little") % u._L
    R = _enc(u, u._mul(r, u._B))
    h = int.from_bytes(hashlib.sha512(R + A + msg).digest(), "little") % u._L
    return R + ((r + h * a) % u._L).to_bytes(32, "little")


def main():
    ap = argparse.ArgumentParser(); sub = ap.add_subparsers(dest="cmd", required=True)
    k = sub.add_parser("keygen"); k.add_argument("key"); k.add_argument("--src", default=os.path.join(HERE, "app"))
    g = sub.add_parser("sign"); g.add_argument("--key", required=True); g.add_argument("manifest"); g.add_argument("--src", default=os.path.join(HERE, "app"))
    e = sub.add_parser("finish"); e.add_argument("--src", required=True); e.add_argument("--out", required=True); e.add_argument("signature")
    r = sub.add_parser("prepare")
    for n in ("--src", "--out", "--version"): r.add_argument(n, required=True)
    r.add_argument("--note", action="append", default=[]); r.add_argument("--runtime", type=int, default=1)
    a = ap.parse_args(); u = load_updater(a.src)
    if a.cmd == "keygen":
        fd = os.open(a.key, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600); seed = os.urandom(32)
        with os.fdopen(fd, "w") as f: f.write(base64.b64encode(seed).decode() + "\n")
        print(base64.b64encode(public(u, seed)).decode()); return
    if a.cmd == "sign":
        seed = base64.b64decode(open(a.key).read())
        print(base64.b64encode(sign(u, seed, open(a.manifest, "rb").read())).decode()); return
    if a.cmd == "finish":
        p = os.path.join(a.out, "pending.json"); m = open(p).read()
        u.check_manifest(m.encode(), a.signature.encode())   # refuses a wrong key
        with open(os.path.join(a.out, "latest.json"), "w") as f: json.dump({"manifest": m, "signature": a.signature}, f)
        os.remove(p); print("Ready to commit and push: version", json.loads(m)["version"]); return
    latest = os.path.join(a.out, "latest.json")
    if os.path.exists(latest):
        old = json.loads(json.load(open(latest))["manifest"])["version"]
        if u.vkey(a.version) <= u.vkey(old): sys.exit(f"Version must be higher than {old}.")
    with open(os.path.join(a.src, "VERSION"), "w") as f: f.write(a.version + "\n")
    files, buf = {}, io.BytesIO()
    with zipfile.ZipFile(buf, "w", zipfile.ZIP_DEFLATED) as z:
        for d, ds, ns in os.walk(a.src):
            ds[:] = sorted(x for x in ds if x not in SKIP)
            for n in sorted(ns):
                rel = os.path.relpath(os.path.join(d, n), a.src)
                if n in SKIP or n.startswith(".") or n.endswith((".pyc", ".md")): continue
                if n.endswith(".py"): compile(open(os.path.join(d, n)).read(), rel, "exec")
                data = open(os.path.join(d, n), "rb").read()
                files[rel] = hashlib.sha256(data).hexdigest(); z.writestr(rel, data)
    os.makedirs(a.out, exist_ok=True); name = f"spektra-gallery-ai-{a.version}.zip"
    open(os.path.join(a.out, name), "wb").write(buf.getvalue())
    m = json.dumps({"version": a.version, "runtime": a.runtime, "notes": a.note, "zip": name,
                    "zip_sha256": hashlib.sha256(buf.getvalue()).hexdigest(), "files": files}, indent=1)
    with open(os.path.join(a.out, "pending.json"), "w", newline="") as f: f.write(m)
    print(f"{name}: {len(files)} files, {len(buf.getvalue())//1024} KB")


main()
