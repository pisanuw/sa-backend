"""Optional preview: compile the CircuiTikZ document when a TeX engine is installed.

The Docker image installs Tectonic (see the Dockerfile). Where no engine is found, such as a laptop
without TeX, `render_document` answers `available: false` and the page hides the rendered view; the
CircuiTikZ source is always produced. With a PDF-to-SVG converter the
preview is an SVG; otherwise it is the PDF plus a PNG picture of it drawn with pypdfium2.

CIRCUITS_RENDER=off turns rendering off; TEX_ENGINE picks tectonic, pdflatex or lualatex (default:
the first one found). TeX runs with a minimal environment (`tex_env`), so it never sees API keys.
"""

import base64
import io
import logging
import os
import shutil
import subprocess
import tempfile
from pathlib import Path

from backend.circuits.schemas import RenderResult

COMPILE_TIMEOUT_S = 90

log = logging.getLogger(__name__)

# All that TeX and the PDF-to-SVG converters see of the server's environment. Everything else (the
# AI provider keys, DATABASE_URL, Supabase settings) is left out: a TeX run needs none of it.
_TEX_ENV_KEYS = (
    "PATH", "HOME", "LANG", "LC_ALL", "LC_CTYPE", "TMPDIR",
    "XDG_CACHE_HOME", "TECTONIC_CACHE_DIR",  # where tectonic keeps the TeX bundle it downloaded
    "TEXMFHOME", "TEXMFVAR", "TEXMFCONFIG", "TEXMFCACHE", "TEXMFCNF",
    "SSL_CERT_FILE", "SSL_CERT_DIR",
)

_ENGINES = {
    "tectonic": lambda tex, out: ["tectonic", "--outdir", str(out), str(tex)],
    "pdflatex": lambda tex, out: ["pdflatex", "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape",
                                  f"-output-directory={out}", str(tex)],
    "lualatex": lambda tex, out: ["lualatex", "-interaction=nonstopmode", "-halt-on-error", "-no-shell-escape",
                                  f"-output-directory={out}", str(tex)],
}


def tex_env() -> dict[str, str]:
    """The environment for TeX subprocesses: the names in _TEX_ENV_KEYS, plus any listed in
    TEX_ENV_PASSTHROUGH (comma-separated; for example HTTPS_PROXY, when tectonic has to download its
    bundle through a proxy)."""
    extra = [k.strip() for k in os.environ.get("TEX_ENV_PASSTHROUGH", "").split(",") if k.strip()]
    env = {k: os.environ[k] for k in (*_TEX_ENV_KEYS, *extra) if os.environ.get(k)}
    env.setdefault("PATH", "/usr/local/bin:/usr/bin:/bin")
    env.setdefault("HOME", tempfile.gettempdir())
    return env


def find_engine() -> str | None:
    if os.environ.get("CIRCUITS_RENDER", "auto") == "off":
        return None
    choice = os.environ.get("TEX_ENGINE", "auto")
    candidates = list(_ENGINES) if choice == "auto" else [choice]
    return next((e for e in candidates if e in _ENGINES and shutil.which(e)), None)


def _pdf_to_svg(pdf: Path) -> bytes | None:
    svg = pdf.with_suffix(".svg")
    if shutil.which("pdftocairo"):
        cmd = ["pdftocairo", "-svg", str(pdf), str(svg)]
    elif shutil.which("dvisvgm"):
        cmd = ["dvisvgm", "--pdf", "-o", str(svg), str(pdf)]
    elif shutil.which("pdf2svg"):
        cmd = ["pdf2svg", str(pdf), str(svg)]
    else:
        return None
    result = subprocess.run(cmd, capture_output=True, timeout=COMPILE_TIMEOUT_S, env=tex_env())
    return svg.read_bytes() if result.returncode == 0 and svg.exists() else None


def _pdf_to_png(pdf: Path) -> bytes | None:
    try:
        import pypdfium2 as pdfium

        doc = pdfium.PdfDocument(str(pdf))
        try:
            img = doc[0].render(scale=3).to_pil()
        finally:
            doc.close()
        buf = io.BytesIO()
        img.save(buf, format="PNG", optimize=True)
        return buf.getvalue()
    except Exception:
        return None


def render_document(document: str) -> RenderResult:
    engine = find_engine()
    if engine is None:
        reason = (
            "Rendering is turned off (CIRCUITS_RENDER=off)."
            if os.environ.get("CIRCUITS_RENDER") == "off"
            else "No TeX engine is installed on this server, so only the CircuiTikZ source is available."
        )
        return RenderResult(available=False, error=reason)

    with tempfile.TemporaryDirectory() as tmp:
        out = Path(tmp)
        tex = out / "circuit.tex"
        tex.write_text(document, encoding="utf-8")
        try:
            result = subprocess.run(
                _ENGINES[engine](tex, out), cwd=out, capture_output=True, text=True, timeout=COMPILE_TIMEOUT_S,
                env=tex_env(),
            )
        except subprocess.TimeoutExpired:
            return RenderResult(available=False, engine=engine, error="The preview took too long to compile.")

        pdf = out / "circuit.pdf"
        if result.returncode != 0 or not pdf.exists():
            # The TeX log is for the server log, not the page: it holds paths and engine output.
            tail = (result.stdout + result.stderr).strip().splitlines()[-15:]
            log.warning("%s exited with %s:\n%s", engine, result.returncode, "\n".join(tail))
            return RenderResult(available=False, engine=engine,
                                error="The preview could not be compiled. The CircuiTikZ source is still available.")

        svg = _pdf_to_svg(pdf)
        if svg is not None:
            return RenderResult(available=True, engine=engine, svg_base64=base64.b64encode(svg).decode("ascii"))
        png = _pdf_to_png(pdf)
        return RenderResult(
            available=True,
            engine=engine,
            pdf_base64=base64.b64encode(pdf.read_bytes()).decode("ascii"),
            png_base64=base64.b64encode(png).decode("ascii") if png else None,
        )


def _warm_up() -> int:
    """`python -m backend.circuits.render`: compile a sample with every kind of part.

    Run it at image build time to fill Tectonic's package cache (TECTONIC_CACHE_DIR), so a running
    instance never downloads TeX packages. Exits 1 when nothing could be rendered.
    """
    from backend.circuits.circuitikz import generate_circuitikz
    from backend.circuits.schemas import Gate, Netlist, Output

    sample = Netlist(
        is_logic_circuit=True, title="Warm-up", inputs=["A", "B", "S", "CLK"],
        gates=[
            Gate(id="XOR1", type="XOR", inputs=["A", "B"]),
            Gate(id="NAND1", type="NAND", inputs=["A", "B"]),
            Gate(id="MUX1", type="MUX", inputs=["XOR1", "NAND1", "S"], pins=["D0", "D1", "S0"]),
            Gate(id="DFF1", type="DFF", inputs=["MUX1", "CLK"], pins=["D", "CLK"]),
        ],
        outputs=[Output(name="Q", source="DFF1")], source_style="printed", confidence=1.0, notes=[],
    )
    result = render_document(generate_circuitikz(sample).document)
    print(f"engine: {result.engine or 'none'}; rendered: {result.available}" + ("" if result.available else f"; {result.error}"))
    return 0 if result.available else 1


if __name__ == "__main__":
    raise SystemExit(_warm_up())
