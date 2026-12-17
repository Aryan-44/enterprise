import docx2txt


def docx_into_text(file_path):
    text = docx2txt.process(file_path).strip()
    return [{"page_number": 1, "text": text}] if text else []
