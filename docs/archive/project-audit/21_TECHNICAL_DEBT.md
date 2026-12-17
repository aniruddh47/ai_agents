# Technical Debt and Improvements

| Location | Evidence | Impact | Priority |
|---|---|---|---|
| `backend/api/development.py` | ~1,230-line controller/router containing workspace, Git, WebSocket, chat, edit and agent endpoints | High coupling and difficult endpoint-level testing | High |
| `backend/services/agent_loop.py` | ~747 lines and many state/tool branches | Hard to prove terminal states and recovery | High |
| `backend/workflows/__init__.py` | “Future LangGraph workflow definitions” | No single workflow composition boundary | Medium |
| `frontend/mantis/src/App.tsx` | ~514 lines with layout, effects, WebSockets and settings | UI orchestration is difficult to port to Webview | High |
| `frontend/mantis/src/services/api.ts` | large unscoped API object and REST/SSE parsing | Extension/client duplication risk | Medium |
| `configs/models.yaml` vs UI | multiple profiles but UI prominently presents GPT-OSS 20B | User model semantics can diverge from actual profile | Medium |
| `scripts/start-mantis.ps1` + wrapper | process ownership and foreground supervisor behavior | Closing launcher can stop services; extension lifecycle needs a dedicated manager | High |
| Feature reports vs current code | historical reports contain Phase 1/partial claims | Documentation can overstate current runtime verification | Medium |
| Agent failure state | worker events can record failure while a row/state appears active | UI can remain “Working” after provider failure | High |
| Frontend settings/theme | settings include disabled/light-only paths in current renderer | Theme customization is incomplete | Low |
| Planned agent packages | README-only production agents | Registry may imply breadth beyond implementation | Medium |
| Testing | strong synthetic tests, limited native Electron/VS Code coverage | Integration regressions can escape | High |

## Review candidates

Search results show TODO/FIXME surfaced by the productivity panel and several future-work comments. These are candidates, not proof of dead code. Files are only classified as potentially unused in `03_FILE_BY_FILE_ANALYSIS.md` when path/config evidence supports it.
