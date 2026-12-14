#!/bin/sh
set -eu
python -m venv /engine
. /engine/bin/activate
pip install uv
mkdir /upstream
fetch() {
  curl -fsSL --retry 4 "https://codeload.github.com/$1/tar.gz/$2" -o "/tmp/$3.tar.gz"
}
fetch meizhong986/WhisperJAV 78748ca0910e7869df3022b193001fc03fd9af37 upstream
tar xf /tmp/upstream.tar.gz --strip-components=1 -C /upstream
fetch SYSTRAN/faster-whisper ed9a06cd89a93e47838f564998a6c09b655d7f43 fw
fetch meizhong986/stable-ts-fix-setup db1358dcc5f4ef7b252a64cdfa7f885e4d60d999 stable
fetch openai/whisper 5f86d1d86363843179951550570367b37c5d6f78 whisper
fetch meizhong986/Qwen3-ASR 10cfb322e42c74cd75a6be622054c9becfeb3082 qwen
export UV_HTTP_TIMEOUT=180 UV_NO_CACHE=1
uv pip install torch==2.11.0 torchaudio==2.11.0 --index-strategy unsafe-best-match --index https://download.pytorch.org/whl/$1
uv pip install /tmp/fw.tar.gz ctranslate2==4.8.3 ffmpeg-python pysrt srt tqdm colorama requests aiofiles regex tiktoken more-itertools 'pydantic<3' PyYAML jsonschema soundfile pydub audioop-lts 'numpy==2.5.*' scipy librosa pyloudnorm auditok silero-vad ten-vad numba psutil scikit-learn setuptools fireredvad==0.0.2 'transformers==5.20.1' accelerate httpx 'pysubtrans>=1.8.0' 'anthropic>=2' openai google-genai google-api-core /tmp/qwen.tar.gz
uv pip install --no-deps /tmp/whisper.tar.gz /tmp/stable.tar.gz
PYTHONPATH=/upstream python -c 'import whisperjav.main,whisperjav.translate.service, qwen_asr'
