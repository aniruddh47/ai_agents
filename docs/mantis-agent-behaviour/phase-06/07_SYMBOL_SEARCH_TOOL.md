# Symbol Search Tool

`search_symbols` is registered in the AgentLoop tool schema and read-only tool set. It validates query, supported kind, optional relative path, and result count. Supported kinds are function, class, method, interface, type, and definition.

Results include name, kind, relative path, line, container, and signature. Indexed results are revalidated against current workspace authorization and file state. If indexing is missing or stale, current-file parsing provides a bounded fallback. Tool observations are appended to the next model request and are journaled like other read tools.
