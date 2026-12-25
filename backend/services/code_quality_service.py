"""Read-only workspace scans for duplicate code and unused imports.

The scanner intentionally uses only the Python standard library so it can run
inside the existing local backend without installing language-specific tools.
JavaScript and TypeScript are tokenized with a small comment/string-aware lexer;
the results are conservative recommendations and never edit workspace files.
"""

from __future__ import annotations

import ast
import hashlib
import io
import keyword
import time
import tokenize
from collections import defaultdict
from dataclasses import dataclass
from datetime import datetime, timezone
from pathlib import Path

from pydantic import BaseModel, Field

from backend.services.workspace_service import WorkspaceError, WorkspaceService


SUPPORTED_SUFFIXES = {".py", ".js", ".jsx", ".mjs", ".cjs", ".ts", ".tsx", ".mts", ".cts"}
MAX_FILES = 5_000
MAX_TOTAL_BYTES = 100_000_000
MAX_DISCOVERY_SECONDS = 5.0
MAX_SCAN_SECONDS = 20.0
MAX_FINDINGS = 500
MAX_SIMILAR_FUNCTIONS = 5_000
MAX_FUNCTION_CANDIDATE_PAIRS = 50_000
MAX_DUPLICATE_CANDIDATE_PAIRS = 50_000
MAX_OCCURRENCES_PER_BLOCK = 100
MIN_DUPLICATE_LINES = 6
MIN_DUPLICATE_TOKENS = 30
MIN_FUNCTION_LINES = 5
MIN_FUNCTION_TOKENS = 30
SIMILARITY_THRESHOLD = 0.82
JS_KEYWORDS = {
    "as", "async", "await", "break", "case", "catch", "class", "const", "continue", "debugger",
    "default", "delete", "do", "else", "export", "extends", "false", "finally", "for", "from",
    "function", "get", "if", "import", "in", "instanceof", "let", "new", "null", "of", "return",
    "set", "static", "super", "switch", "this", "throw", "true", "try", "typeof", "undefined",
    "var", "void", "while", "with", "yield", "type", "interface", "implements", "enum", "namespace",
}


class CodeLocation(BaseModel):
    path: str
    start_line: int = Field(ge=1)
    end_line: int = Field(ge=1)
    name: str | None = None


class DuplicateBlockFinding(BaseModel):
    line_count: int
    token_count: int
    occurrences: list[CodeLocation]


class SimilarFunctionFinding(BaseModel):
    similarity: float = Field(ge=0, le=1)
    functions: list[CodeLocation]


class UnusedImportFinding(BaseModel):
    path: str
    line: int = Field(ge=1)
    language: str
    module: str
    imported_name: str
    local_name: str
    recommendation: str


class CodeQualityScanResult(BaseModel):
    workspace_id: str
    scanned_at: str
    complete: bool
    files_scanned: int
    source_bytes_scanned: int
    skipped_files: int
    duration_ms: int
    duplicate_blocks: list[DuplicateBlockFinding] = Field(default_factory=list)
    similar_functions: list[SimilarFunctionFinding] = Field(default_factory=list)
    unused_imports: list[UnusedImportFinding] = Field(default_factory=list)
    warnings: list[str] = Field(default_factory=list)


@dataclass(frozen=True)
class LexToken:
    value: str
    line: int
    kind: str


@dataclass(frozen=True)
class FunctionRecord:
    path: str
    name: str
    start_line: int
    end_line: int
    shape: tuple[str, ...]
    shingles: frozenset[int]


class CodeQualityService:
    """Find substantial duplicate blocks and likely unused imports safely."""

    def __init__(self, workspace_service: WorkspaceService):
        self.workspace_service = workspace_service

    def scan(self, workspace_id: str) -> CodeQualityScanResult:
        started = time.monotonic()
        files, discovery = self.workspace_service.list_files_with_metadata(
            workspace_id,
            max_files=MAX_FILES,
            max_duration_seconds=MAX_DISCOVERY_SECONDS,
            max_total_bytes=MAX_TOTAL_BYTES,
        )
        complete = bool(discovery.get("complete", True))
        skipped = int(discovery.get("files_skipped", 0))
        source_bytes = 0
        files_scanned = 0
        warnings: list[str] = []
        line_signatures: dict[str, list[tuple[int, bytes, int]]] = {}
        duplicate_seeds: dict[tuple[bytes, ...], list[tuple[str, int]]] = defaultdict(list)
        functions: list[FunctionRecord] = []
        unused_imports: list[UnusedImportFinding] = []

        source_files = [item for item in files if item.kind == "file" and Path(item.path).suffix.lower() in SUPPORTED_SUFFIXES]
        if not complete:
            warnings.append("Workspace discovery reached a file, size, or time limit; results are partial.")
        for item in source_files:
            if time.monotonic() - started >= MAX_SCAN_SECONDS:
                complete = False
                warnings.append("The scan time limit was reached; remaining source files were not scanned.")
                break
            try:
                content, size = self.workspace_service.read_file(workspace_id, item.path)
            except (OSError, UnicodeError, WorkspaceError) as exc:
                skipped += 1
                complete = False
                warnings.append(f"Skipped {item.path}: {self._safe_error(exc)}")
                continue
            source_bytes += size
            files_scanned += 1
            language = self._language(item.path)
            try:
                tokens = self._python_tokens(content) if language == "python" else self._javascript_tokens(content)
            except (tokenize.TokenError, IndentationError, SyntaxError, ValueError) as exc:
                tokens = []
                warnings.append(f"Could not fully tokenize {item.path}: {self._safe_error(exc)}")

            lines = self._line_signatures(tokens)
            line_signatures[item.path] = lines
            self._add_duplicate_seeds(item.path, lines, duplicate_seeds)
            if language == "python":
                file_unused, file_functions, parse_warning = self._python_analysis(item.path, content, tokens)
            else:
                file_unused, file_functions = self._javascript_analysis(item.path, tokens)
                parse_warning = None
            unused_imports.extend(file_unused)
            functions.extend(file_functions[: max(0, MAX_SIMILAR_FUNCTIONS - len(functions))])
            if parse_warning:
                warnings.append(f"Could not parse {item.path}: {parse_warning}")
            if len(unused_imports) >= MAX_FINDINGS or len(functions) >= MAX_SIMILAR_FUNCTIONS:
                complete = False
                warnings.append("A finding or function limit was reached; results may be incomplete.")
                break

        duplicate_blocks, duplicate_candidates_truncated = self._duplicate_blocks(duplicate_seeds, line_signatures)
        if duplicate_candidates_truncated:
            complete = False
            warnings.append("Exact-duplicate comparison reached its pair limit; some candidates were not compared.")
        similar_functions, function_candidates_truncated = self._similar_functions(functions)
        if function_candidates_truncated:
            complete = False
            warnings.append("Similar-function comparison reached its pair limit; some candidates were not compared.")
        if len(duplicate_blocks) + len(similar_functions) + len(unused_imports) > MAX_FINDINGS:
            complete = False
            warnings.append(f"Results were capped at {MAX_FINDINGS} findings.")
        remaining = MAX_FINDINGS
        duplicate_blocks = duplicate_blocks[:remaining]
        remaining -= len(duplicate_blocks)
        similar_functions = similar_functions[:remaining]
        remaining -= len(similar_functions)
        unused_imports = unused_imports[:remaining]
        return CodeQualityScanResult(
            workspace_id=workspace_id,
            scanned_at=datetime.now(timezone.utc).isoformat(),
            complete=complete,
            files_scanned=files_scanned,
            source_bytes_scanned=source_bytes,
            skipped_files=skipped,
            duration_ms=max(0, int((time.monotonic() - started) * 1000)),
            duplicate_blocks=duplicate_blocks,
            similar_functions=similar_functions,
            unused_imports=unused_imports,
            warnings=warnings[:100],
        )

    @staticmethod
    def _language(path: str) -> str:
        return "python" if Path(path).suffix.lower() == ".py" else "typescript" if Path(path).suffix.lower() in {".ts", ".tsx", ".mts", ".cts"} else "javascript"

    @staticmethod
    def _safe_error(exc: Exception) -> str:
        return str(exc)[:240] or exc.__class__.__name__

    @staticmethod
    def _python_tokens(content: str) -> list[LexToken]:
        output: list[LexToken] = []
        ignored = {tokenize.ENCODING, tokenize.COMMENT, tokenize.NL, tokenize.NEWLINE, tokenize.INDENT, tokenize.DEDENT, tokenize.ENDMARKER}
        for item in tokenize.generate_tokens(io.StringIO(content).readline):
            if item.type in ignored:
                continue
            kind = "name" if item.type == tokenize.NAME else "literal" if item.type in {tokenize.STRING, tokenize.NUMBER} else "op"
            output.append(LexToken(item.string, item.start[0], kind))
        return output

    @staticmethod
    def _javascript_tokens(content: str) -> list[LexToken]:
        result: list[LexToken] = []
        i = 0
        line = 1
        length = len(content)
        while i < length:
            char = content[i]
            if char in " \t\r\f\v":
                i += 1
                continue
            if char == "\n":
                line += 1
                i += 1
                continue
            if content.startswith("//", i):
                end = content.find("\n", i + 2)
                i = length if end < 0 else end
                continue
            if content.startswith("/*", i):
                end = content.find("*/", i + 2)
                stop = length if end < 0 else end + 2
                line += content.count("\n", i, stop)
                i = stop
                continue
            if char in "'\"`":
                quote = char
                start_line = line
                start = i
                i += 1
                interpolation: list[LexToken] = []
                while i < length:
                    if content[i] == "\\":
                        i = min(length, i + 2)
                        continue
                    if content[i] == quote:
                        i += 1
                        break
                    if quote == "`" and content.startswith("${", i):
                        i += 2
                        depth = 1
                        expr_start = i
                        expression_line = line
                        while i < length and depth:
                            if content[i] == "{": depth += 1
                            elif content[i] == "}": depth -= 1
                            if content[i] == "\n": line += 1
                            i += 1
                        expr = content[expr_start:max(expr_start, i - 1)]
                        interpolation.extend(
                            LexToken(item.value, item.line + expression_line - 1, item.kind)
                            for item in CodeQualityService._javascript_tokens(expr)
                        )
                        continue
                    if content[i] == "\n": line += 1
                    i += 1
                result.append(LexToken(content[start:i], start_line, "literal"))
                result.extend(interpolation)
                continue
            if char.isalpha() or char in "_$" or ord(char) >= 128:
                start = i
                i += 1
                while i < length and (content[i].isalnum() or content[i] in "_$" or ord(content[i]) >= 128): i += 1
                result.append(LexToken(content[start:i], line, "name"))
                continue
            if char.isdigit():
                start = i
                i += 1
                while i < length and (content[i].isalnum() or content[i] in "._"): i += 1
                result.append(LexToken(content[start:i], line, "literal"))
                continue
            operator = next((item for item in ("===", "!==", ">>>", "...", "=>", "==", "!=", "<=", ">=", "++", "--", "&&", "||", "??", "?.", "**", "+=", "-=", "*=", "/=", "<<", ">>", "??=", "?.") if content.startswith(item, i)), char)
            result.append(LexToken(operator, line, "op"))
            i += len(operator)
        return result

    @staticmethod
    def _line_signatures(tokens: list[LexToken]) -> list[tuple[int, bytes, int]]:
        grouped: dict[int, list[str]] = defaultdict(list)
        for token in tokens:
            grouped[token.line].append(token.value)
        output = []
        for line, values in sorted(grouped.items()):
            if not values:
                continue
            digest = hashlib.blake2b("\x1f".join(values).encode("utf-8", errors="replace"), digest_size=8).digest()
            output.append((line, digest, len(values)))
        return output

    @classmethod
    def _add_duplicate_seeds(
        cls, path: str, lines: list[tuple[int, bytes, int]], seeds: dict[tuple[bytes, ...], list[tuple[str, int]]]
    ) -> None:
        for start in range(max(0, len(lines) - MIN_DUPLICATE_LINES + 1)):
            window = lines[start:start + MIN_DUPLICATE_LINES]
            token_count = sum(item[2] for item in window)
            if token_count < MIN_DUPLICATE_TOKENS:
                continue
            key = tuple(item[1] for item in window)
            locations = seeds[key]
            if len(locations) < MAX_OCCURRENCES_PER_BLOCK:
                locations.append((path, start))

    @classmethod
    def _duplicate_blocks(
        cls,
        seeds: dict[tuple[bytes, ...], list[tuple[str, int]]],
        lines_by_file: dict[str, list[tuple[int, bytes, int]]],
    ) -> tuple[list[DuplicateBlockFinding], bool]:
        grouped: dict[tuple[bytes, ...], dict[tuple[str, int, int], CodeLocation]] = defaultdict(dict)
        token_counts: dict[tuple[bytes, ...], int] = defaultdict(int)
        pairs_checked = 0
        truncated = False
        for locations in seeds.values():
            if len(locations) < 2:
                continue
            for left_index in range(len(locations) - 1):
                path_a, start_a = locations[left_index]
                for right_index in range(left_index + 1, len(locations)):
                    pairs_checked += 1
                    if pairs_checked > MAX_DUPLICATE_CANDIDATE_PAIRS:
                        truncated = True
                        break
                    path_b, start_b = locations[right_index]
                    lines_a = lines_by_file[path_a]
                    lines_b = lines_by_file[path_b]
                    if path_a == path_b and abs(start_a - start_b) < MIN_DUPLICATE_LINES:
                        continue
                    low_a, low_b = start_a, start_b
                    high_a, high_b = start_a + MIN_DUPLICATE_LINES, start_b + MIN_DUPLICATE_LINES
                    while low_a > 0 and low_b > 0 and lines_a[low_a - 1][1] == lines_b[low_b - 1][1]:
                        low_a -= 1; low_b -= 1
                    while high_a < len(lines_a) and high_b < len(lines_b) and lines_a[high_a][1] == lines_b[high_b][1]:
                        high_a += 1; high_b += 1
                    signature = tuple(item[1] for item in lines_a[low_a:high_a])
                    token_counts[signature] = max(token_counts[signature], sum(item[2] for item in lines_a[low_a:high_a]))
                    block_tokens = sum(item[2] for item in lines_a[low_a:high_a])
                    if len(signature) < MIN_DUPLICATE_LINES or block_tokens < MIN_DUPLICATE_TOKENS:
                        continue
                    location_a = CodeLocation(path=path_a, start_line=lines_a[low_a][0], end_line=lines_a[high_a - 1][0])
                    location_b = CodeLocation(path=path_b, start_line=lines_b[low_b][0], end_line=lines_b[high_b - 1][0])
                    grouped[signature][(path_a, location_a.start_line, location_a.end_line)] = location_a
                    grouped[signature][(path_b, location_b.start_line, location_b.end_line)] = location_b
                if truncated:
                    break
            if truncated:
                break
        findings = [
            DuplicateBlockFinding(line_count=len(signature), token_count=token_counts[signature], occurrences=sorted(locations.values(), key=lambda item: (item.path.casefold(), item.start_line)))
            for signature, locations in grouped.items() if len(locations) > 1
        ]
        return sorted(findings, key=lambda item: (-item.token_count, item.occurrences[0].path.casefold(), item.occurrences[0].start_line))[:MAX_FINDINGS], truncated

    @classmethod
    def _python_analysis(cls, path: str, content: str, tokens: list[LexToken]) -> tuple[list[UnusedImportFinding], list[FunctionRecord], str | None]:
        try:
            tree = ast.parse(content)
        except (SyntaxError, ValueError) as exc:
            return [], cls._python_functions(path, tokens, None), str(exc).splitlines()[0][:200]
        used = {node.id for node in ast.walk(tree) if isinstance(node, ast.Name) and not isinstance(node.ctx, ast.Store)}
        findings: list[UnusedImportFinding] = []
        for node in ast.walk(tree):
            aliases: list[ast.alias]
            if isinstance(node, ast.Import):
                aliases = node.names
                module = ""
                language = "python"
            elif isinstance(node, ast.ImportFrom):
                aliases = node.names
                prefix = "." * node.level
                module = prefix + (node.module or "")
                language = "python"
            else:
                continue
            if isinstance(node, ast.ImportFrom) and node.module == "__future__":
                continue
            for alias in aliases:
                if alias.name == "*":
                    continue
                local_name = alias.asname or (alias.name.split(".", 1)[0] if isinstance(node, ast.Import) else alias.name)
                if local_name in used:
                    continue
                findings.append(UnusedImportFinding(
                    path=path, line=int(getattr(alias, "lineno", getattr(node, "lineno", 1))), language=language,
                    module=module or alias.name, imported_name=alias.name, local_name=local_name,
                    recommendation=f"Consider removing '{local_name}' from this import if it has no required import side effects.",
                ))
        return findings, cls._python_functions(path, tokens, tree), None

    @classmethod
    def _python_functions(cls, path: str, tokens: list[LexToken], tree: ast.AST | None) -> list[FunctionRecord]:
        result: list[FunctionRecord] = []
        if tree is None:
            return result
        for node in ast.walk(tree):
            if not isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)) or not node.end_lineno:
                continue
            body_tokens = [item for item in tokens if node.lineno <= item.line <= node.end_lineno]
            record = cls._function_record(path, node.name, node.lineno, node.end_lineno, body_tokens)
            if record:
                result.append(record)
        return result

    @classmethod
    def _javascript_analysis(cls, path: str, tokens: list[LexToken]) -> tuple[list[UnusedImportFinding], list[FunctionRecord]]:
        findings: list[UnusedImportFinding] = []
        excluded: set[int] = set()
        imports: list[tuple[int, int, list[tuple[str, str, int]] , str]] = []
        for index, token in enumerate(tokens):
            if token.value != "import" or index + 1 >= len(tokens) or tokens[index + 1].value in {"(", "."}:
                continue
            end = index + 1
            while end < len(tokens) and tokens[end].value != "from" and tokens[end].kind != "literal" and tokens[end].value != ";":
                end += 1
            if end < len(tokens) and tokens[end].value == "from":
                end += 1
                while end < len(tokens) and tokens[end].kind != "literal" and tokens[end].value != ";": end += 1
            elif index + 1 < len(tokens) and tokens[index + 1].kind == "literal":
                end = index + 1
            else:
                continue
            statement_end = min(end, len(tokens) - 1)
            if statement_end < index + 1:
                continue
            declaration = tokens[index + 1:statement_end + 1]
            module = next((item.value[1:-1] for item in declaration if item.kind == "literal"), "")
            bindings = cls._js_import_bindings(declaration, token.line)
            imports.append((index, statement_end, bindings, module))
            excluded.update(range(index, statement_end + 1))
        used_names = {item.value for index, item in enumerate(tokens) if index not in excluded and item.kind == "name"}
        for _, _, bindings, module in imports:
            for imported_name, local_name, line in bindings:
                if local_name in used_names:
                    continue
                findings.append(UnusedImportFinding(
                    path=path, line=line, language=cls._language(path), module=module,
                    imported_name=imported_name, local_name=local_name,
                    recommendation=f"Consider removing '{local_name}' from this import if the module has no required side effects.",
                ))
        return findings, cls._javascript_functions(path, tokens)

    @staticmethod
    def _js_import_bindings(declaration: list[LexToken], import_line: int) -> list[tuple[str, str, int]]:
        if not declaration or declaration[0].kind == "literal":
            return []
        # Declaration ends immediately before `from`'s module literal.
        module_index = next((index for index, item in enumerate(declaration) if item.value == "from"), len(declaration))
        header = declaration[:module_index]
        values = [item.value for item in header]
        bindings: list[tuple[str, str, int]] = []
        open_brace = values.index("{") if "{" in values else -1
        if open_brace > 0:
            default = next((item for item in header[:open_brace] if item.kind == "name" and item.value != "type"), None)
            if default:
                bindings.append(("default", default.value, default.line))
        elif open_brace < 0:
            if values and values[0] == "*":
                if len(header) > 2 and header[1].value == "as":
                    bindings.append(("*", header[2].value, header[2].line))
            else:
                default_index = 1 if values and values[0] == "type" else 0
                if default_index < len(header) and header[default_index].kind == "name":
                    bindings.append(("default", header[default_index].value, header[default_index].line))
            return bindings
        if open_brace >= 0:
            close_brace = values.index("}", open_brace + 1) if "}" in values[open_brace + 1:] else len(header)
            segment: list[LexToken] = []
            for item in header[open_brace + 1:close_brace] + [LexToken(",", import_line, "op")]:
                if item.value == ",":
                    names = [part for part in segment if part.kind == "name" and part.value != "type"]
                    if names:
                        as_index = next((idx for idx, part in enumerate(segment) if part.value == "as"), -1)
                        imported = names[0].value
                        local = next((part.value for idx, part in enumerate(segment) if as_index >= 0 and idx > as_index), imported)
                        local_token = next((part for part in segment if part.value == local), names[0])
                        bindings.append((imported, local, local_token.line))
                    segment = []
                else:
                    segment.append(item)
        return bindings

    @classmethod
    def _javascript_functions(cls, path: str, tokens: list[LexToken]) -> list[FunctionRecord]:
        result: list[FunctionRecord] = []
        i = 0
        while i < len(tokens):
            start = i
            name = "<anonymous>"
            open_paren = -1
            if tokens[i].value == "function":
                open_paren = next((j for j in range(i + 1, min(len(tokens), i + 80)) if tokens[j].value == "("), -1)
                if open_paren >= 0 and open_paren > i + 1 and tokens[i + 1].kind == "name": name = tokens[i + 1].value
            elif tokens[i].value == "=>":
                if i + 1 < len(tokens) and tokens[i + 1].value == "{":
                    start = i
                    while start > 0 and tokens[start - 1].value not in {";", "{", "}", ","}: start -= 1
                    for j in range(start, i):
                        if tokens[j].value in {"const", "let", "var"} and j + 1 < i:
                            name = tokens[j + 1].value
                            break
                    open_paren = i + 1
            else:
                i += 1
                continue
            body_open = -1
            if open_paren >= 0:
                if tokens[i].value == "function":
                    depth = 0
                    close = -1
                    for j in range(open_paren, min(len(tokens), open_paren + 300)):
                        if tokens[j].value == "(": depth += 1
                        elif tokens[j].value == ")":
                            depth -= 1
                            if depth == 0: close = j; break
                    if close >= 0:
                        body_open = next((j for j in range(close + 1, min(len(tokens), close + 60)) if tokens[j].value in {"{", ";", "=>"}), -1)
                        if body_open >= 0 and tokens[body_open].value != "{": body_open = -1
                else:
                    body_open = open_paren
            if body_open >= 0:
                depth = 0
                close_body = -1
                for j in range(body_open, len(tokens)):
                    if tokens[j].value == "{": depth += 1
                    elif tokens[j].value == "}":
                        depth -= 1
                        if depth == 0: close_body = j; break
                if close_body > body_open:
                    record = cls._function_record(path, name, tokens[start].line, tokens[close_body].line, tokens[start:close_body + 1])
                    if record: result.append(record)
                    i = close_body + 1
                    continue
            i += 1
        return result

    @classmethod
    def _function_record(cls, path: str, name: str, start: int, end: int, tokens: list[LexToken]) -> FunctionRecord | None:
        if end - start + 1 < MIN_FUNCTION_LINES or not MIN_FUNCTION_TOKENS <= len(tokens) <= 5_000:
            return None
        shape = tuple(
            "ID" if item.kind == "name" and not ((path.endswith(".py") and keyword.iskeyword(item.value)) or (not path.endswith(".py") and item.value in JS_KEYWORDS)) else "LIT" if item.kind == "literal" else item.value
            for item in tokens
        )
        shingles = frozenset(cls._hash_shingle(shape[index:index + 5]) for index in range(max(1, len(shape) - 4)))
        return FunctionRecord(path=path, name=name, start_line=start, end_line=end, shape=shape, shingles=shingles)

    @staticmethod
    def _hash_shingle(values: tuple[str, ...]) -> int:
        return int.from_bytes(hashlib.blake2b("\x1f".join(values).encode("utf-8"), digest_size=8).digest(), "big")

    @classmethod
    def _similar_functions(cls, functions: list[FunctionRecord]) -> list[SimilarFunctionFinding]:
        bands: dict[tuple[int, int], set[int]] = defaultdict(set)
        signatures: list[int] = []
        for function in functions:
            weights = [0] * 64
            shingles = sorted(function.shingles)
            if len(shingles) > 256:
                shingles = shingles[:: max(1, len(shingles) // 256)][:256]
            for value in shingles:
                for bit in range(64): weights[bit] += 1 if (value >> bit) & 1 else -1
            signature = sum((1 << bit) for bit, weight in enumerate(weights) if weight >= 0)
            signatures.append(signature)
            index = len(signatures) - 1
            for band in range(8): bands[(band, (signature >> (band * 8)) & 0xFF)].add(index)
        candidates: set[tuple[int, int]] = set()
        truncated = False
        for indexes in bands.values():
            ordered = sorted(indexes)
            for position, first in enumerate(ordered):
                for second in ordered[position + 1:]:
                    candidates.add((first, second))
                    if len(candidates) >= MAX_FUNCTION_CANDIDATE_PAIRS:
                        truncated = True
                        break
                if truncated:
                    break
            if truncated:
                break
        pairs: list[SimilarFunctionFinding] = []
        for first, second in candidates:
            a, b = functions[first], functions[second]
            if a.path == b.path and not (a.end_line < b.start_line or b.end_line < a.start_line):
                continue
            small, large = sorted((len(a.shape), len(b.shape)))
            if not large or small / large < 0.65:
                continue
            union = len(a.shingles | b.shingles)
            similarity = len(a.shingles & b.shingles) / union if union else 0.0
            if similarity < SIMILARITY_THRESHOLD:
                continue
            pairs.append(SimilarFunctionFinding(
                similarity=round(similarity, 3),
                functions=[
                    CodeLocation(path=a.path, start_line=a.start_line, end_line=a.end_line, name=a.name),
                    CodeLocation(path=b.path, start_line=b.start_line, end_line=b.end_line, name=b.name),
                ],
            ))
        return sorted(pairs, key=lambda item: (-item.similarity, item.functions[0].path.casefold(), item.functions[0].start_line))[:MAX_FINDINGS], truncated


__all__ = ["CodeQualityScanResult", "CodeQualityService"]
