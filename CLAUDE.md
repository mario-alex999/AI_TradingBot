# Working agreements for this repository

Standing instructions from the project owner. Follow them in every session without being asked again.

1. **Merge when verified.** After a change is tested and its pull request is open, merge the pull request into the
   default branch (`claude/aurum-frontend-foundation`). Both Vercel projects (`aurum-ai`, `aurum-api`) deploy production
   from that branch, so confirm the deployments come up healthy after each merge.
2. **Update every affected documentation section.** With each change, bring all related docs up to date in the same
   pull request: the module document (`AURUM_AI/docs/MODULE_08_WF08_xx.md`), the "Built workflows" table and the "What is
   deliberately NOT built" section in `AURUM_AI/docs/MODULE_08_README.md`, install steps, configuration tables and test
   lists. No section may still describe the previous state.
3. **Save every n8n workflow in the repository.** Each workflow that runs in n8n has its importable JSON in
   `AURUM_AI/n8n/workflows/`, with the API address and tokens replaced by placeholders
   (`REPLACE_WITH_AURUM_SERVICE_TOKEN`, `REPLACE_WITH_AURUM_WEBHOOK_TOKEN`). Add it to
   `AURUM_AI/tests/orchestration/test_workflow_files.py`. Never commit a real token, password or `.env` file.

## Safety rules that always apply

- AURUM never approves a trade from automation, and nothing but Module 09 places, modifies or closes an order. n8n only
  sequences calls; the backend modules decide.
- Module 09 (`aurum/execution`) trades only on allowed DEMO accounts, only for requests a person approved in Module 07,
  and only after a fresh Module 06 check at the moment of sending. It ships switched off (`EXECUTION_MODE=off`). Never
  add live (real-money) trading, an endpoint that submits an order, or a retry of an order whose outcome is unknown.
- n8n must never connect to MT5 or the broker. Module 01 is read-only and demo accounts only.
- Module 06 makes risk decisions; Module 07 records human approvals. Workflows report those decisions unchanged. The one
  exception, asked for by the owner: a signed-in person may override a Module 06 BLOCK made only of limit rules
  (`aurum/risk/rules.py` `OVERRIDABLE`) after reviewing it, through Module 07 (`AURUM_AI/docs/module07/RISK_OVERRIDE.md`).
  Never let automation, n8n or a request body override a block, and never add data, broker, market, loss-limit or lock
  rules to `OVERRIDABLE`.
