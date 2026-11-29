"""Run one translation with the locally installed OPUS-MT models."""
import sys
from pathlib import Path

import ctranslate2
import sentencepiece


def main():
    root = Path(sys.argv[1])
    source = sentencepiece.SentencePieceProcessor(model_file=str(root / 'source.spm'))
    target = sentencepiece.SentencePieceProcessor(model_file=str(root / 'target.spm'))
    translator = ctranslate2.Translator(str(root), intra_threads=2)
    tokens = source.encode(sys.stdin.read(), out_type=str) + ['</s>']
    result = translator.translate_batch([tokens], beam_size=4, max_decoding_length=192)
    print(target.decode(result[0].hypotheses[0]))


if __name__ == '__main__':
    main()
