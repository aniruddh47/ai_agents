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
- `tests/unit/test_protected_storage_concurrency.py::test_key_creation_race_returns_one_shared_key`
  can intermittently fail on Windows when a spawned worker cannot access the
  temporary `LOCALAPPDATA` protection-key directory. The observed error is
  `ProtectedStorageError: The local Mantis protection key could not be
  accessed.` while the other worker succeeds. This has reproduced as an
  environment permission/access failure, not as two different keys being
  created; 20 isolated reruns passed and the subsequent full backend suite
  passed. Manual verification also passed.
