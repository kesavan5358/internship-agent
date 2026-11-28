"""Regenerate the synthetic CV fixtures: uv run python tests/fixtures/make_fixtures.py"""
import subprocess
from pathlib import Path

from docx import Document

HERE = Path(__file__).parent

doc = Document()
doc.add_heading("Aisha Rahman", 0)
doc.add_paragraph("Dubai, UAE | aisha.rahman.test@example.com | +971 50 123 4567 | linkedin.com/in/aisha-rahman-test | github.com/aisha-test")
doc.add_heading("Education", 1)
doc.add_paragraph("Example University Dubai - Bachelor of Computer Science (Cyber Security), 2024 - 2027")
doc.add_heading("Skills", 1)
doc.add_paragraph("Python, Bash, Wireshark, Nmap, Splunk, Linux administration")
doc.add_heading("Projects", 1)
doc.add_paragraph("Home SOC Lab (March 2026)")
doc.add_paragraph("Deployed Splunk Free on an Ubuntu VM and forwarded logs from 3 Windows hosts", style="List Bullet")
doc.add_paragraph("Wrote 12 detection searches for brute-force and port-scan activity", style="List Bullet")
doc.add_paragraph("Packet Analysis Toolkit (November 2025)")
doc.add_paragraph("Built a Python script that summarises PCAP files with Scapy", style="List Bullet")
doc.add_heading("Certifications", 1)
doc.add_paragraph("CompTIA Security+ (in progress)")
doc.add_heading("Achievements", 1)
doc.add_paragraph("Top 10% in the university CTF, 2025")
doc.save(HERE / "synthetic_cv.docx")
subprocess.run(["soffice", "--headless", "--convert-to", "pdf", "--outdir", str(HERE), str(HERE / "synthetic_cv.docx")],
               check=True, capture_output=True)
print("wrote", *sorted(p.name for p in HERE.glob("synthetic_cv.*")))
