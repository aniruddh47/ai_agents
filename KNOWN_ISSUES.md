# Known issues

- Integrated-terminal read/capture has not been verified in a real VS Code
  window. The extension contract and mocked/runtime tests cover the behavior,
  but this checkout does not have a successful real-host result for it.
- The secure real VS Code Extension Host test is blocked on this Windows
  machine before the extension loads. The installed VS Code Electron sandbox
  cannot read its installation directory because of its ACL (`install_dir_access`;
  exit code `2147483651`). The regular extension suite and managed offline
  backend smoke test pass.
- The backend suite emits existing FastAPI and LangGraph deprecation warnings.
  They do not currently fail tests, but should be addressed during a future
  dependency/lifecycle maintenance pass.
