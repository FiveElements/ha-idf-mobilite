# Développement

```bash
python -m venv .venv
.venv/bin/pip install -r requirements-test.txt
.venv/bin/pytest tests -q --cov=custom_components.idf_mobilite --cov-branch --cov-fail-under=95
.venv/bin/mypy custom_components/idf_mobilite
.venv/bin/ruff check custom_components tests fuzz scripts
.venv/bin/ruff format --check custom_components tests fuzz scripts
```

Sous Windows, Home Assistant importe `fcntl` : lancer la suite dans Docker ou WSL
(voir `AGENTS.md`).

Publication : `git tag vX.Y.Z && git push origin vX.Y.Z` sur un commit de
`main` dont les vérifications sont vertes. Le workflow inscrit la version dans
le `manifest.json` du zip installé par HACS.
