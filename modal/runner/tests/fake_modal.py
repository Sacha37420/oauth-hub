"""Faux exécutable `modal` (et faux `python` pour geturl.py) des essais. Jamais appelé par Modal.

Installé par les essais dans un dossier temporaire, sous les noms `modal` et `fakepython`, avec
`scenario.json` à côté. Enregistre chaque appel (argv, environnement, pid) dans `calls.jsonl`, puis
applique la première règle dont `match` est un préfixe des arguments :
    {"match": [...], "rc": 0, "stdout": "", "stderr": "", "sleep": 0,
     "touch": "<fichier écrit au démarrage avec le pid>", "wait_for": "<fichier attendu>"}
Pour `fakepython`, les « arguments » comparés sont ["geturl", LAB_SERVICE].
"""
import json
import os
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))


def main():
    prog = os.path.basename(sys.argv[0])
    args = sys.argv[1:]
    if prog == "fakepython":
        args = ["geturl", os.environ.get("LAB_SERVICE", "")]
    with open(os.path.join(HERE, "scenario.json"), encoding="utf-8") as f:
        rules = json.load(f)["rules"]
    with open(os.path.join(HERE, "calls.jsonl"), "a", encoding="utf-8") as f:
        f.write(json.dumps({"prog": prog, "argv": sys.argv, "args": args,
                            "env": dict(os.environ), "pid": os.getpid(),
                            "cwd": os.getcwd()}) + "\n")
    rule = next((r for r in rules if args[:len(r["match"])] == r["match"]), {})
    if rule.get("touch"):
        with open(rule["touch"], "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    if rule.get("wait_for"):
        deadline = time.time() + 30
        while not os.path.exists(rule["wait_for"]) and time.time() < deadline:
            time.sleep(0.02)
    if rule.get("sleep"):
        time.sleep(rule["sleep"])
    sys.stdout.write(rule.get("stdout", ""))
    sys.stderr.write(rule.get("stderr", ""))
    return rule.get("rc", 0)


if __name__ == "__main__":
    sys.exit(main())
