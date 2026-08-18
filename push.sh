#!/bin/bash
# One-shot: push this folder to GitHub, replacing whatever is on the remote.
# Run:  bash push.sh   (it will ask for your GitHub token, input stays hidden)
set -e
cd "$(dirname "$0")"
read -r -s -p "Paste your GitHub token (ghp_...): " TOKEN; echo
git init -b main 2>/dev/null || git init 2>/dev/null || true
git add -A
git -c user.name="Sailesh125" -c user.email="sailesharchie@gmail.com" \
    commit -m "GenAI Architecture Advisor — Phases 0-3: LangGraph agent on Bedrock AgentCore (text/diagram/repo review, golden-pattern codegen, WA Tool write-back)" \
    2>/dev/null || echo "(nothing new to commit)"
git branch -M main
# --force: the remote only holds GitHub's auto-generated initial commit,
# which we intentionally replace with the real project.
git push --force "https://${TOKEN}@github.com/Sailesh125/genai-architecture-advisor.git" main
echo
echo "Done! Your repo: https://github.com/Sailesh125/genai-architecture-advisor"
