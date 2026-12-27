"""The probe script reaches the shell unchanged through Kubernetes command expansion (TEAMBRAVO-117).

Kubernetes rewrites a container command before running it: $$ becomes $, and $(NAME) is
replaced by the variable NAME if it is defined. Unescaped, probe.sh's "/tmp/read.$$" was
/tmp/read.$ outside $(...) and /tmp/read.<pid> inside it, so the S3 read-back always failed.
"""
import importlib.util
import os
import re
import unittest

REPO = os.path.abspath(os.path.join(os.path.dirname(__file__), "..", ".."))
spec = importlib.util.spec_from_file_location("vsa", os.path.join(REPO, "scripts", "verify_service_access.py"))
vsa = importlib.util.module_from_spec(spec)
spec.loader.exec_module(vsa)


def kubelet_expand(text, env):
    """k8s.io/kubernetes third_party/forked/golang/expansion.Expand, for container commands."""
    out, i = [], 0
    while i < len(text):
        if text[i] == "$" and i + 1 < len(text):
            nxt = text[i + 1]
            if nxt == "$":
                out.append("$"); i += 2; continue
            if nxt == "(":
                end = text.find(")", i + 2)
                if end != -1:
                    name = text[i + 2:end]
                    out.append(env[name] if name in env else text[i:end + 1]); i = end + 1; continue
        out.append(text[i]); i += 1
    return "".join(out)


class CommandEscaping(unittest.TestCase):
    def test_probe_script_reaches_the_shell_unchanged(self):
        with open(vsa.PROBE, encoding="utf-8") as fh:
            script = fh.read()
        self.assertIn("$$", script)  # the case that broke: PID-based temporary files
        env = {"BUCKET": "linkly-x-dev-1", "QUEUE_URL": "https://sqs.example.invalid/q", "EXPECT": "service",
               "HOME": "/tmp", "AWS_REGION": "eu-west-2"}
        manifest = vsa.job_manifest("probe-x", "links-dev", "svc", env, script)
        command = manifest["spec"]["template"]["spec"]["containers"][0]["command"]
        self.assertEqual(command[:2], ["/bin/sh", "-c"])
        self.assertEqual(kubelet_expand(command[2], env), script)

    def test_unescaped_script_would_be_changed(self):
        # The expansion model reproduces the live failure (outside=/tmp/read.$, inside=/tmp/read.<pid>).
        broken = kubelet_expand('get /tmp/read.$$; [ "$(cat /tmp/read.$$)" ]', {})
        self.assertEqual(broken, 'get /tmp/read.$; [ "$(cat /tmp/read.$$)" ]')


if __name__ == "__main__":
    unittest.main()
