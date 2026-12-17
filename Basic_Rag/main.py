import logging
import os

from dotenv import load_dotenv
from groq import Groq

# Run as a module from the project root: python -m Basic_Rag.main
from .Text_extractors.document_to_text import document_into_text
from .Text_extractors.docx_to_text import docx_into_text
from .embeddings import get_embeddings, question_embedding
from .errors import ApiError
from .parsing import chunk_blocks, parse_docx, parse_markdown, parse_pdf
from .prompt import build_messages
from .vector_storage import build_index, search

DEFAULT_DOCUMENT_PATH = os.path.join(
    os.path.dirname(os.path.abspath(__file__)),
    'Pantheose — Problem Statement.docx',
)
DEBUG = False

logger = logging.getLogger(__name__)
conversation_history = []


def _fallback_blocks(pages):
    return [{'type': 'paragraph', 'text': page['text'], 'page': page['page_number']} for page in pages]


def load_blocks(path, ocr=None):
    """Headings, paragraphs and tables of a PDF, DOCX or stored text (Markdown) file.

    ocr reads scanned PDF pages (see parsing.parse_pdf); without it they are skipped.
    """
    extension = os.path.splitext(path)[1].lower()
    if extension == '.pdf':
        try:
            return parse_pdf(path, ocr)
        except ApiError:
            raise  # a reason to show the user, such as too many scanned pages
        except Exception:
            # Unusual PDFs can trip the layout parser; plain text extraction still works.
            logger.warning("structured PDF parsing failed, using plain text", exc_info=True)
            return _fallback_blocks(document_into_text(path))
    if extension == '.docx':
        try:
            return parse_docx(path)
        except Exception:
            logger.warning("structured DOCX parsing failed, using plain text", exc_info=True)
            pages = docx_into_text(path)
            return [{**block, 'page': None} for block in _fallback_blocks(pages)]
    if extension == '.txt':
        with open(path, encoding='utf-8') as text_file:
            return parse_markdown(text_file.read())
    raise ValueError(f"Unsupported document type: {extension or 'no extension'}")


def load_chunks(path, ocr=None):
    return chunk_blocks(load_blocks(path, ocr), os.path.basename(path))


def main():
    load_dotenv()
    client = Groq(api_key=os.getenv('groq_api_key'))

    print("Loading and indexing the document...")
    all_chunks = load_chunks(DEFAULT_DOCUMENT_PATH)
    index = build_index(get_embeddings(all_chunks))
    print(f"Ready: {len(all_chunks)} chunks indexed. Type 'exit' to quit.\n")

    while True:
        question = input("Enter your question: ").strip()
        if not question:
            continue
        if question.lower() in ('exit', 'quit'):
            print("Goodbye!")
            break

        relevant_chunks = search(index, question_embedding(question), all_chunks, debug=DEBUG)
        messages = build_messages(relevant_chunks, question, conversation_history[-20:])

        if DEBUG:
            print("\n===== FINAL PROMPT =====\n" + messages[-1]["content"])

        response = client.chat.completions.create(
            model="openai/gpt-oss-20b",
            messages=messages,
            max_completion_tokens=8192,
        )

        answer = response.choices[0].message.content.strip()

        print("\nAnswer:\n", answer, "\n")

        conversation_history.append({
            "role": "user",
            "content": question,
        })

        conversation_history.append({
            "role": "assistant",
            "content": answer,
        })


if __name__ == "__main__":
    main()