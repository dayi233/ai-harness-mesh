"""Generate synthetic test documents in memory."""
import io
import zipfile


def sample_docx(text="UART-OK"):
    stream = io.BytesIO()
    with zipfile.ZipFile(stream, "w") as z:
        z.writestr("word/document.xml", (
            '<w:document xmlns:w="http://schemas.openxmlformats.org/wordprocessingml/2006/main"><w:body>'
            '<w:p><w:r><w:t>'+text+'</w:t></w:r></w:p>'
            '<w:p><w:r><w:rPr><w:vanish/></w:rPr><w:t>private</w:t></w:r></w:p>'
            '<w:del><w:p><w:r><w:t>deleted</w:t></w:r></w:p></w:del>'
            '</w:body></w:document>'))
        z.writestr("word/comments.xml","comments are not part of body text")
    return stream.getvalue()


def sample_pdf(encrypted=False):
    from pypdf import PdfWriter
    from pypdf.generic import DictionaryObject, NameObject, DecodedStreamObject
    writer = PdfWriter()
    font = DictionaryObject({NameObject(k): NameObject(v) for k,v in (
        ("/Type","/Font"),("/Subtype","/Type1"),("/BaseFont","/Helvetica"))})
    for line in ("First sample","Second sample",None):
        page = writer.add_blank_page(width=400, height=500)
        if line:
            stream = DecodedStreamObject()
            stream.set_data(("BT /T 12 Tf 24 440 Td ("+line+") Tj ET").encode())
            page[NameObject("/Resources")] = DictionaryObject({
                NameObject("/Font"):DictionaryObject({NameObject("/T"):font})})
            page[NameObject("/Contents")] = stream
    if encrypted:
        writer.encrypt("sample")
    data=io.BytesIO()
    writer.write(data)
    return data.getvalue()
