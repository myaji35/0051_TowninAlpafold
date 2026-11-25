"""Print the report with the repository's Playwright installation."""

import subprocess
from pathlib import Path


def print_pdf(html_path, pdf_path):
    script = Path(__file__).with_name("print_pdf.cjs")
    subprocess.run(
        ["node", str(script), str(Path(html_path).resolve()), str(Path(pdf_path).resolve())],
        check=True,
    )
