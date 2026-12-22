"""
Report and Data Export Module.
Supports exporting reports, investigations, and findings to Markdown, JSON, CSV, and HTML.
"""

from typing import Dict, Any, List
import html
import json
import csv
import io

# Spreadsheet applications execute cells starting with these characters as formulas.
_CSV_FORMULA_PREFIXES = ("=", "+", "-", "@", "\t", "\r")


def _csv_safe(value: Any) -> Any:
    """Neutralise spreadsheet formula injection in exported text cells (OWASP CSV injection)."""
    if isinstance(value, str) and value.startswith(_CSV_FORMULA_PREFIXES):
        return "'" + value
    return value


def export_to_markdown(report_data: Dict[str, Any]) -> str:
    """Return report formatted as Markdown."""
    return report_data.get("markdown", "")


def export_to_json(data: Any) -> str:
    """Return JSON string representation with standard indentation."""
    return json.dumps(data, indent=2, default=str)


def export_to_html(report_data: Dict[str, Any]) -> str:
    """Return clean standalone HTML representation of report."""
    # Report text includes collected third-party content and model output: escape everything.
    title = html.escape(str(report_data.get("title", "Analyst Report")))
    sections = report_data.get("sections", {})
    gen_at = html.escape(str(report_data.get("generated_at", "")))

    html_parts = [
        "<!DOCTYPE html>",
        "<html>",
        "<head>",
        f"<title>{title}</title>",
        "<meta charset='utf-8'>",
        "<style>",
        "body { font-family: -apple-system, BlinkMacSystemFont, 'Segoe UI', Roboto, sans-serif; line-height: 1.6; color: #1a1a1a; max-width: 900px; margin: 40px auto; padding: 0 20px; }",
        "h1 { border-bottom: 2px solid #333; padding-bottom: 8px; }",
        "h2 { color: #0f4c81; margin-top: 24px; border-bottom: 1px solid #ccc; padding-bottom: 4px; }",
        "h3 { color: #333; margin-top: 18px; }",
        "table { border-collapse: collapse; width: 100%; margin: 15px 0; }",
        "th, td { border: 1px solid #ddd; padding: 8px; text-align: left; }",
        "th { background-color: #f2f2f2; }",
        ".meta { color: #666; font-size: 0.9em; margin-bottom: 20px; }",
        "</style>",
        "</head>",
        "<body>",
        f"<h1>{title}</h1>",
        f"<div class='meta'>Generated: {gen_at} | Classification: PUBLIC / ANALYST USE</div>",
    ]

    for heading, text in sections.items():
        html_parts.append(f"<h2>{html.escape(str(heading))}</h2>")
        # Format newlines into paragraphs
        paragraphs = str(text or "").split("\n\n")
        for p in paragraphs:
            safe = html.escape(p)
            if p.startswith("|"):  # Simple table fallback
                html_parts.append(f"<pre>{safe}</pre>")
            else:
                html_parts.append(f"<p>{safe.replace(chr(10), '<br>')}</p>")

    html_parts.append("</body></html>")
    return "\n".join(html_parts)


def export_findings_to_csv(findings: List[Dict[str, Any]]) -> str:
    """Export analytic findings list to CSV string."""
    output = io.StringIO()
    writer = csv.writer(output)
    writer.writerow(["id", "investigation_id", "finding", "confidence", "evidence_ids", "analyst_validated"])
    for f in findings or []:
        if not isinstance(f, dict):
            continue
        cites = "; ".join(f.get("evidence_ids") or [])
        writer.writerow([
            f.get("id"),
            f.get("investigation_id"),
            _csv_safe(f.get("finding", "")),
            _csv_safe(f.get("confidence") or "Moderate"),
            _csv_safe(cites),
            bool(f.get("analyst_validated", False)),
        ])
    return output.getvalue()
