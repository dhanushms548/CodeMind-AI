"""Real static analysis and compiler diagnostics service for Python, Java, and C."""

from __future__ import annotations

import ast
import json
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path
from typing import Any

from radon.complexity import cc_visit
from radon.metrics import mi_visit

from utils.language_utils import build_clean_subprocess_env, build_safe_filename

# Matches javac diagnostics like: Main.java:4: error: ';' expected
JAVAC_DIAG_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):\s*(?P<kind>error|warning|note):\s*(?P<msg>.+)$"
)
# Matches gcc diagnostics like: main.c:4:12: error: expected ';' before 'return'
GCC_DIAG_RE = re.compile(
    r"^(?P<file>.+?):(?P<line>\d+):(?:(?P<col>\d+):)?\s*(?P<kind>fatal error|error|warning|note):\s*(?P<msg>.+)$"
)


def _get_code_line(code: str, line_no: int | None) -> str | None:
    if not line_no or line_no < 1:
        return None
    lines = code.splitlines()
    if line_no <= len(lines):
        return lines[line_no - 1]
    return None


def _classify_python_pylint_issue(symbol: str, msg_id: str, message: str) -> tuple[str, str, str, str]:
    """Map a pylint finding to (category, explanation, reason, suggested_correction)."""
    lower = message.lower()

    if symbol in {"syntax-error", "indentation-error"} or msg_id.startswith("E00"):
        return (
            "Syntax Error",
            f"Python could not parse this line: {message}.",
            "The code violates Python syntax or indentation rules.",
            "Check brackets, parentheses, colons, quotes, and indentation around this line.",
        )
    if symbol in {"undefined-variable", "used-before-assignment", "undefined-all-variable"}:
        return (
            "Reference Error",
            f"A variable or identifier is referenced before being defined: {message}.",
            "The identifier has not been assigned in the current or enclosing scope, or its name is misspelled.",
            "Declare/assign the variable before using it or verify the spelling.",
        )
    if symbol in {"import-error", "no-name-in-module", "relative-beyond-top-level"}:
        return (
            "Import Error",
            f"Module or symbol import failed: {message}.",
            "The module is not installed in the Python environment or the import path/name is incorrect.",
            "Verify the module name, check spelling, or ensure the required package is installed.",
        )
    if symbol in {
        "no-member",
        "too-many-function-args",
        "no-value-for-parameter",
        "unexpected-keyword-arg",
        "unsupported-binary-operation",
        "unsubscriptable-object",
        "not-callable",
        "invalid-unary-operand-type",
    } or "type" in lower:
        return (
            "Type Error",
            f"Incompatible type or invalid object/function usage: {message}.",
            "An operation, attribute lookup, or function call does not match the object's type or signature.",
            "Verify variable types and function arguments match what is expected.",
        )
    if symbol in {"unreachable", "using-constant-test", "comparison-with-itself", "pointless-statement"}:
        return (
            "Logical Error",
            f"Potential logic issue detected: {message}.",
            "The control flow or expression evaluates trivially or cannot be reached.",
            "Review the condition or statement order to ensure the intended logic executes.",
        )
    if "division by zero" in lower:
        return (
            "Runtime Error",
            f"Potential division by zero: {message}.",
            "Dividing by zero raises ZeroDivisionError at runtime.",
            "Ensure the divisor is non-zero or add a guard condition before dividing.",
        )
    return (
        "Compilation Error" if msg_id.startswith(("E", "F")) else "Logical Error",
        message,
        "Static analysis flagged this construct as erroneous or risky.",
        "Review this line and adjust the code to resolve the analyzer warning.",
    )


def _classify_c_or_java_diagnostic(language: str, message: str, kind: str) -> tuple[str, str, str, str]:
    """Classify javac/gcc diagnostic messages into required error categories."""
    lower = message.lower()

    if any(k in lower for k in ["expected", "unclosed", "illegal start", "stray", "unterminated", "parse error"]):
        return (
            "Syntax Error",
            f"{language.upper()} syntax error: {message}.",
            "Required punctuation (such as `;`, `)`, `}`, or quotes) is missing or misplaced.",
            "Inspect the indicated line and preceding line for missing delimiters or typos.",
        )
    if any(k in lower for k in ["no such file or directory", "package ", "does not exist", "cannot find module"]):
        return (
            "Import Error",
            f"Missing header/package/import: {message}.",
            "The referenced header file, library, or package could not be resolved by the compiler.",
            "Check the `#include` or `import` spelling and make sure the library is available.",
        )
    if any(k in lower for k in ["incompatible types", "conversion", "invalid operands", "cannot be applied to", "format ‘", "expects argument of type"]):
        return (
            "Type Error",
            f"Type mismatch error: {message}.",
            "Values or expressions of incompatible data types were combined or passed to a function.",
            "Ensure declared variable types, format specifiers, and function argument types match.",
        )
    if any(k in lower for k in ["undeclared", "cannot find symbol", "undefined reference", "was not declared"]):
        return (
            "Reference Error",
            f"Undefined symbol or missing declaration: {message}.",
            "A variable, function, or class is used without being declared or linked in scope.",
            "Declare the identifier before use, check spelling/case, or include its header/definition.",
        )
    if any(k in lower for k in ["pointer", "null", "segmentation", "free", "array subscript", "buffer", "uninitialized", "dangling", "sizeof"]):
        return (
            "Memory Error",
            f"Potential memory or pointer safety issue: {message}.",
            "Improper pointer handling, out-of-bounds indexing, or uninitialized memory access can corrupt memory or crash.",
            "Initialize pointers/variables before use, check array bounds, and match pointer types.",
        )
    if any(k in lower for k in ["division by zero", "divide by zero"]):
        return (
            "Runtime Error",
            f"Division by zero detected: {message}.",
            "Dividing by zero causes undefined behavior in C or ArithmeticException in Java.",
            "Guard against zero divisors before performing division or modulo.",
        )

    category = "Compilation Error" if "error" in kind else "Logical Error"
    return (
        category,
        message,
        f"The {language.upper()} compiler reported a {kind} at this location.",
        "Fix the reported compiler issue and re-analyze the code.",
    )


def _check_python_ast_traps(code: str, tree: ast.AST) -> list[dict[str, Any]]:
    """Run deterministic AST checks for obvious runtime traps like literal division by zero."""
    findings: list[dict[str, Any]] = []
    for node in ast.walk(tree):
        if isinstance(node, ast.BinOp) and isinstance(node.op, (ast.Div, ast.FloorDiv, ast.Mod)):
            if isinstance(node.right, ast.Constant) and node.right.value in (0, 0.0):
                findings.append(
                    {
                        "id": f"ast-divzero-{node.lineno}",
                        "category": "Runtime Error",
                        "severity": "error",
                        "source": "python-ast",
                        "title": "Division by Zero",
                        "line": node.lineno,
                        "column": (node.col_offset or 0) + 1,
                        "original_message": "ZeroDivisionError: division by zero",
                        "explanation": "This expression divides or takes modulo by literal zero.",
                        "reason": "Dividing by zero is mathematically undefined and always raises ZeroDivisionError in Python.",
                        "suggested_correction": "Replace 0 with a non-zero value or add a conditional check before dividing.",
                        "code_snippet": _get_code_line(code, node.lineno),
                    }
                )
    return findings


def _analyze_python(code: str) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []
    tools_used: list[str] = ["python-compile"]
    compiler_output_parts: list[str] = []

    # 1. Python syntax & compilation check
    parsed_tree: ast.AST | None = None
    try:
        parsed_tree = ast.parse(code, filename="main.py")
        compile(parsed_tree, "main.py", "exec")
    except IndentationError as exc:
        line_no = exc.lineno or 1
        col_no = exc.offset or 1
        msg = f"IndentationError: {exc.msg} (line {line_no})"
        compiler_output_parts.append(msg)
        diagnostics.append(
            {
                "id": f"py-indent-{line_no}",
                "category": "Syntax Error",
                "severity": "error",
                "source": "python-compiler",
                "title": "Indentation Error",
                "line": line_no,
                "column": col_no,
                "original_message": msg,
                "explanation": f"Unexpected or inconsistent indentation on line {line_no}.",
                "reason": "Python uses indentation to define code blocks; mismatched spaces or missing indented blocks cause IndentationError.",
                "suggested_correction": "Align indentation consistently (typically 4 spaces per block level).",
                "code_snippet": _get_code_line(code, line_no),
            }
        )
    except SyntaxError as exc:
        line_no = exc.lineno or 1
        col_no = exc.offset or 1
        msg = f"SyntaxError: {exc.msg} (line {line_no}, column {col_no})"
        compiler_output_parts.append(msg)
        explanation = f"Invalid Python syntax on line {line_no}: {exc.msg}."
        reason = "The Python parser encountered an unexpected token or unclosed delimiter."
        suggestion = "Check for missing closing parentheses `)`, brackets `]`, quotes, or colons `:`."
        if "was never closed" in (exc.msg or "") or "EOF" in (exc.msg or ""):
            reason = "An opening parenthesis, bracket, brace, or string quote was opened but never closed."
            suggestion = "Add the matching closing delimiter at the end of the statement."
        diagnostics.append(
            {
                "id": f"py-syntax-{line_no}",
                "category": "Syntax Error",
                "severity": "error",
                "source": "python-compiler",
                "title": "Python Syntax Error",
                "line": line_no,
                "column": col_no,
                "original_message": msg,
                "explanation": explanation,
                "reason": reason,
                "suggested_correction": suggestion,
                "code_snippet": _get_code_line(code, line_no),
            }
        )

    if parsed_tree is not None:
        diagnostics.extend(_check_python_ast_traps(code, parsed_tree))

    # 2. Radon complexity & maintainability metrics (only if AST parsed)
    maintainability_index: float | None = None
    max_cc: int | None = None
    if parsed_tree is not None:
        try:
            tools_used.append("radon")
            maintainability_index = round(float(mi_visit(code, multi=True)), 2)
            blocks = cc_visit(code)
            if blocks:
                max_cc = max(b.complexity for b in blocks)
        except Exception:
            pass

    # 3. Pylint and Bandit in isolated temporary directory
    with tempfile.TemporaryDirectory(prefix="codemind_py_") as tmpdir:
        src_path = Path(tmpdir) / "main.py"
        src_path.write_text(code, encoding="utf-8")
        clean_env = build_clean_subprocess_env(tmpdir)

        # Pylint (skip if syntax already failed to avoid duplicate noise, or run for non-syntax)
        if parsed_tree is not None:
            try:
                pylint_cmd = [
                    sys.executable,
                    "-m",
                    "pylint",
                    "--output-format=json2",
                    "--score=n",
                    "--disable=C0114,C0115,C0116,C0103",
                    str(src_path),
                ]
                proc = subprocess.run(
                    pylint_cmd,
                    capture_output=True,
                    text=True,
                    timeout=25,
                    env=clean_env,
                    cwd=tmpdir,
                )
                tools_used.append("pylint")
                raw = proc.stdout.strip()
                if raw:
                    parsed = json.loads(raw)
                    messages = parsed.get("messages", []) if isinstance(parsed, dict) else parsed
                    for idx, item in enumerate(messages[:25]):
                        msg_type = item.get("type", "warning")
                        symbol = item.get("symbol", "")
                        msg_id = item.get("messageId", item.get("message-id", ""))
                        msg_text = item.get("message", "")
                        line_no = item.get("line")
                        col_no = item.get("column")
                        category, expl, reason, fix = _classify_python_pylint_issue(
                            symbol, str(msg_id), msg_text
                        )
                        severity = "error" if msg_type in {"error", "fatal"} else "warning"
                        compiler_output_parts.append(
                            f"pylint [{msg_id}/{symbol}] line {line_no}: {msg_text}"
                        )
                        diagnostics.append(
                            {
                                "id": f"pylint-{msg_id}-{line_no}-{idx}",
                                "category": category,
                                "severity": severity,
                                "source": "pylint",
                                "title": symbol.replace("-", " ").title() or "Pylint Issue",
                                "line": line_no,
                                "column": (col_no + 1) if isinstance(col_no, int) else None,
                                "original_message": f"[{msg_id}] {msg_text}",
                                "explanation": expl,
                                "reason": reason,
                                "suggested_correction": fix,
                                "code_snippet": _get_code_line(code, line_no),
                            }
                        )
            except Exception:
                pass

        # Bandit security scanner
        security_warnings = 0
        if parsed_tree is not None:
            try:
                bandit_cmd = [
                    sys.executable,
                    "-m",
                    "bandit",
                    "-f",
                    "json",
                    "-q",
                    str(src_path),
                ]
                proc = subprocess.run(
                    bandit_cmd,
                    capture_output=True,
                    text=True,
                    timeout=15,
                    env=clean_env,
                    cwd=tmpdir,
                )
                tools_used.append("bandit")
                raw = proc.stdout.strip()
                if raw:
                    b_data = json.loads(raw)
                    results = b_data.get("results", [])
                    security_warnings = len(results)
                    for idx, issue in enumerate(results[:10]):
                        line_no = issue.get("line_number")
                        test_name = issue.get("test_name", "Security Issue")
                        issue_text = issue.get("issue_text", "")
                        sev = issue.get("issue_severity", "MEDIUM").lower()
                        compiler_output_parts.append(
                            f"bandit [{issue.get('test_id')}] line {line_no}: {issue_text}"
                        )
                        diagnostics.append(
                            {
                                "id": f"bandit-{issue.get('test_id')}-{line_no}-{idx}",
                                "category": "Runtime Error" if "exec" in test_name else "Logical Error",
                                "severity": "error" if sev == "high" else "warning",
                                "source": "bandit",
                                "title": f"Security: {test_name.replace('_', ' ').title()}",
                                "line": line_no,
                                "column": None,
                                "original_message": f"[{issue.get('test_id')}] {issue_text}",
                                "explanation": f"Security check flagged potential vulnerability: {issue_text}",
                                "reason": "Static security analysis detected a potentially unsafe API or pattern.",
                                "suggested_correction": "Replace with a safer standard library alternative or validate inputs carefully.",
                                "code_snippet": _get_code_line(code, line_no),
                            }
                        )
            except Exception:
                pass

    return {
        "diagnostics": diagnostics,
        "compiler_output": "\n".join(compiler_output_parts),
        "metrics": {
            "lines_of_code": len(code.splitlines()),
            "maintainability_index": maintainability_index,
            "max_cyclomatic_complexity": max_cc,
            "security_warnings": security_warnings,
            "tools_used": tools_used,
        },
    }


def _analyze_java(code: str) -> dict[str, Any]:
    diagnostics: list[dict[str, Any]] = []
    tools_used: list[str] = []
    javac_bin = shutil.which("javac")
    if not javac_bin:
        return {
            "diagnostics": [
                {
                    "id": "java-compiler-missing",
                    "category": "Compilation Error",
                    "severity": "error",
                    "source": "javac",
                    "title": "JDK Compiler Not Found",
                    "line": None,
                    "column": None,
                    "original_message": "javac executable was not found on PATH.",
                    "explanation": "The Java compiler (javac) is required to analyze and compile Java programs.",
                    "reason": "JDK is either not installed or its bin folder is not on system PATH.",
                    "suggested_correction": "Install Oracle JDK or Eclipse Temurin JDK 17+ and add its bin folder to PATH.",
                    "code_snippet": None,
                }
            ],
            "compiler_output": "javac executable not found on PATH.",
            "metrics": {
                "lines_of_code": len(code.splitlines()),
                "tools_used": [],
            },
        }

    tools_used.append("javac")
    filename = build_safe_filename("java", code)
    with tempfile.TemporaryDirectory(prefix="codemind_java_") as tmpdir:
        src_path = Path(tmpdir) / filename
        src_path.write_text(code, encoding="utf-8")
        clean_env = build_clean_subprocess_env(tmpdir)

        proc = subprocess.run(
            [javac_bin, "-Xlint:all", "-encoding", "UTF-8", str(src_path)],
            capture_output=True,
            text=True,
            timeout=15,
            env=clean_env,
            cwd=tmpdir,
        )
        output = (proc.stderr or proc.stdout or "").strip()
        lines = output.splitlines()
        i = 0
        idx = 0
        while i < len(lines):
            line = lines[i]
            match = JAVAC_DIAG_RE.match(line)
            if match:
                line_no = int(match.group("line"))
                kind = match.group("kind")
                msg = match.group("msg").strip()
                col_no: int | None = None
                # Look ahead for caret '^' line to calculate column
                if i + 2 < len(lines) and "^" in lines[i + 2]:
                    col_no = lines[i + 2].find("^") + 1
                category, expl, reason, fix = _classify_c_or_java_diagnostic("java", msg, kind)
                diagnostics.append(
                    {
                        "id": f"javac-{line_no}-{idx}",
                        "category": category,
                        "severity": "error" if kind == "error" else "warning",
                        "source": "javac",
                        "title": msg.split(":")[0][:64] if msg else "Java Diagnostic",
                        "line": line_no,
                        "column": col_no,
                        "original_message": f"{kind}: {msg}",
                        "explanation": expl,
                        "reason": reason,
                        "suggested_correction": fix,
                        "code_snippet": _get_code_line(code, line_no),
                    }
                )
                idx += 1
            i += 1

        if proc.returncode != 0 and not diagnostics and output:
            diagnostics.append(
                {
                    "id": "javac-general-error",
                    "category": "Compilation Error",
                    "severity": "error",
                    "source": "javac",
                    "title": "Java Compilation Error",
                    "line": 1,
                    "column": None,
                    "original_message": output[:500],
                    "explanation": "The Java compiler failed to compile the source file.",
                    "reason": "See the compiler diagnostic message for details.",
                    "suggested_correction": "Verify class name, imports, and method signatures.",
                    "code_snippet": _get_code_line(code, 1),
                }
            )

    return {
        "diagnostics": diagnostics,
        "compiler_output": output,
        "metrics": {
            "lines_of_code": len(code.splitlines()),
            "tools_used": tools_used,
        },
    }


def _analyze_c(code: str) -> dict[str, Any]:
    from config import settings
    from services.code_executor import _check_docker_status

    diagnostics: list[dict[str, Any]] = []
    tools_used: list[str] = []
    gcc_bin = shutil.which("gcc")
    use_docker_gcc = False

    if not gcc_bin:
        docker_status = _check_docker_status()
        if docker_status.get("docker_running") and docker_status.get("sandbox_image_ready"):
            use_docker_gcc = True
        else:
            return {
                "diagnostics": [
                    {
                        "id": "c-compiler-missing",
                        "category": "Compilation Error",
                        "severity": "error",
                        "source": "gcc",
                        "title": "GCC Compiler Not Found",
                        "line": None,
                        "column": None,
                        "original_message": "gcc executable was not found on PATH.",
                        "explanation": "GCC is required to analyze and compile C programs.",
                        "reason": "MinGW-w64 / MSYS2 GCC is not installed or not on system PATH.",
                        "suggested_correction": "Install MSYS2/MinGW-w64 GCC and add its bin folder to PATH.",
                        "code_snippet": None,
                    }
                ],
                "compiler_output": "gcc executable not found on PATH.",
                "metrics": {
                    "lines_of_code": len(code.splitlines()),
                    "tools_used": [],
                },
            }

    tools_used.append("gcc-docker" if use_docker_gcc else "gcc")
    with tempfile.TemporaryDirectory(prefix="codemind_c_") as tmpdir:
        src_path = Path(tmpdir) / "main.c"
        src_path.write_text(code, encoding="utf-8")
        clean_env = build_clean_subprocess_env(tmpdir)

        if use_docker_gcc:
            docker_bin = shutil.which("docker") or "docker"
            mount_src = str(Path(tmpdir).resolve())
            cmd = [
                docker_bin,
                "run",
                "--rm",
                "--network=none",
                "--cap-drop=ALL",
                "--security-opt=no-new-privileges",
                "--read-only",
                "--tmpfs",
                "/tmp:rw,noexec,nosuid,size=32m",
                "-v",
                f"{mount_src}:/work:ro",
                "-w",
                "/work",
                settings.docker_sandbox_image,
                "gcc",
                "-Wall",
                "-Wextra",
                "-Wformat",
                "-Wdiv-by-zero",
                "-fsyntax-only",
                "main.c",
            ]
            proc = subprocess.run(
                cmd,
                capture_output=True,
                text=True,
                timeout=20,
            )
        else:
            proc = subprocess.run(
                [
                    gcc_bin,
                    "-Wall",
                    "-Wextra",
                    "-Wformat",
                    "-Wdiv-by-zero",
                    "-fsyntax-only",
                    str(src_path),
                ],
                capture_output=True,
                text=True,
                timeout=15,
                env=clean_env,
                cwd=tmpdir,
            )
        output = (proc.stderr or proc.stdout or "").strip()
        idx = 0
        for line in output.splitlines():
            match = GCC_DIAG_RE.match(line)
            if match:
                line_no = int(match.group("line"))
                col_str = match.group("col")
                col_no = int(col_str) if col_str else None
                kind = match.group("kind")
                if kind == "note":
                    continue
                msg = match.group("msg").strip()
                category, expl, reason, fix = _classify_c_or_java_diagnostic("c", msg, kind)
                diagnostics.append(
                    {
                        "id": f"gcc-{line_no}-{idx}",
                        "category": category,
                        "severity": "error" if "error" in kind else "warning",
                        "source": "gcc",
                        "title": msg.split("[")[0].strip()[:64] or "GCC Diagnostic",
                        "line": line_no,
                        "column": col_no,
                        "original_message": f"{kind}: {msg}",
                        "explanation": expl,
                        "reason": reason,
                        "suggested_correction": fix,
                        "code_snippet": _get_code_line(code, line_no),
                    }
                )
                idx += 1

        if proc.returncode != 0 and not diagnostics and output:
            diagnostics.append(
                {
                    "id": "gcc-general-error",
                    "category": "Compilation Error",
                    "severity": "error",
                    "source": "gcc",
                    "title": "C Compilation Error",
                    "line": 1,
                    "column": None,
                    "original_message": output[:500],
                    "explanation": "GCC reported a compilation failure.",
                    "reason": "Check syntax, headers, and type declarations.",
                    "suggested_correction": "Fix the compiler error shown in compiler output.",
                    "code_snippet": _get_code_line(code, 1),
                }
            )

    return {
        "diagnostics": diagnostics,
        "compiler_output": output,
        "metrics": {
            "lines_of_code": len(code.splitlines()),
            "tools_used": tools_used,
        },
    }


def run_static_analysis(language: str, code: str) -> dict[str, Any]:
    """Run real compiler and static analysis checks for the given language."""
    if language == "python":
        return _analyze_python(code)
    if language == "java":
        return _analyze_java(code)
    if language == "c":
        return _analyze_c(code)
    raise ValueError(f"Unsupported language: {language}")


def validate_code_for_execution(language: str, code: str) -> tuple[bool, list[dict[str, Any]]]:
    """
    Validate code using the real language parser/compiler before allowing execution
    of AI-generated corrections.
    """
    if not code or not code.strip():
        return False, [
            {
                "id": "empty-correction",
                "category": "Syntax Error",
                "severity": "error",
                "source": "validator",
                "title": "Empty Code",
                "line": 1,
                "column": 1,
                "original_message": "Corrected code is empty.",
                "explanation": "Generated correction produced empty source code.",
                "reason": "No executable code was returned.",
                "suggested_correction": "Retry AI code correction.",
                "code_snippet": None,
            }
        ]

    if language == "python":
        try:
            tree = ast.parse(code, filename="corrected.py")
            compile(tree, "corrected.py", "exec")
            return True, []
        except SyntaxError as exc:
            return False, [
                {
                    "id": f"val-py-syntax-{exc.lineno or 1}",
                    "category": "Syntax Error",
                    "severity": "error",
                    "source": "python-validator",
                    "title": "Syntax Validation Failed",
                    "line": exc.lineno or 1,
                    "column": exc.offset or 1,
                    "original_message": str(exc),
                    "explanation": f"Validation failed: {exc.msg}",
                    "reason": "The corrected Python code still contains a syntax error.",
                    "suggested_correction": "Review the corrected code manually before running.",
                    "code_snippet": _get_code_line(code, exc.lineno),
                }
            ]

    result = run_static_analysis(language, code)
    errors = [d for d in result["diagnostics"] if d.get("severity") == "error"]
    return len(errors) == 0, result["diagnostics"]
