import sys
objs = {
1: b"<< /Type /Catalog /Pages 2 0 R >>",
2: b"<< /Type /Pages /Kids [3 0 R] /Count 1 >>",
3: b"<< /Type /Page /Parent 2 0 R /MediaBox [0 0 300 200] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> /ExtGState << /G 6 0 R >> >> >>",
4: None,
5: b"<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>",
6: b"<< /Type /ExtGState /CA 1 >>",
}
stream = b"BT /F1 18 Tf 20 100 Td (Warn test) Tj ET"
objs[4] = b"<< /Length %d >>\nstream\n" % len(stream) + stream + b"\nendstream"
out = bytearray(b"%PDF-1.4\n")
off = {}
for n in sorted(objs):
    off[n] = len(out)
    out += b"%d 0 obj\n" % n + objs[n] + b"\nendobj\n"
x = len(out)
out += b"xref\n0 7\n0000000000 65535 f \n"
for n in range(1,7):
    o = 0 if n == 6 else off[n]
    out += b"%010d 00000 n \n" % o
out += b"trailer\n<< /Size 7 /Root 1 0 R >>\nstartxref\n%d\n%%%%EOF\n" % x
open(sys.argv[1],"wb").write(out)
