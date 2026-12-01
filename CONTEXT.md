# Context

- **Cell**: one `execute_code` invocation; a session kernel keeps Python state
  across cells.
- **Guarded call**: a tool call that a cell makes through the Hermes RPC stub
  (`hermes_tools`). It is dispatched through `handle_function_call`, so
  approvals and `pre_tool_call` hooks apply. Each cell has a tool-call budget
  (`code_execution.max_tool_calls`, default 50).
- **Backend**: where a helper's commands and writes go. `HermesBackend` uses
  guarded calls; `LocalBackend` uses `subprocess` and the filesystem directly.
- **Hot path**: a pure CPU function declared in `bench/hot-paths.json` with
  the evidence that made it hot.
