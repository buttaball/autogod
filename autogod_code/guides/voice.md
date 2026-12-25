---
description: Talk instead of type: hold space in the chat bar, talk, let go. The words stream into the input box as you speak (Kyutai STT on this computer's NVIDIA GPU; nothing leaves it).
needs: an NVIDIA graphics card (about 2.5 GB of its memory while voice is on), a microphone, about 8 GB free disk
size: about 7 GB (PyTorch with CUDA about 4.5 GB, Kyutai's speech model 2.3 GB)
---
# Voice

After this, click anywhere on the chat screen, then HOLD space and talk. The words appear in the
box as you speak, about half a second behind you. Let go of space and it stops. Read it, then press enter; nothing
is sent on its own. A quick tap of space still types a space.

The speech model is Kyutai STT 1B (English and French), run on the GPU by a small server that AUTOGOD starts on
the first hold of space (the very first time takes about 30 seconds to warm up). It quits after half an hour
with no talking, to give the graphics card back. If a Kyutai server is already running on this machine (set
`voice_server:` in config.yaml, or a dictation tool that already runs one), AUTOGOD uses that one and nothing installs.

If step 2 can't find a microphone on Linux, the mic reader needs the PortAudio library from the system
(Fedora: portaudio, Debian and Ubuntu: libportaudio2). Tell the user to install it (it needs their password),
then run that step again.

Set it up by running each step's `do` with bash, then its `check`; a step is done only when its check exits 0.
{python} means the Python running AUTOGOD (sys.executable), {venvdir:kyutai} means ~/.autogod/kyutai/venv, and
{venv:kyutai} is its Python (bin/python, or Scripts\python.exe on Windows).

1. Find an NVIDIA graphics card
   check: nvidia-smi -L
2. Install the mic reader (sounddevice) and find a microphone
   do: {python} -m pip install sounddevice
   check: {python} -c "import sounddevice as sd; print(sd.query_devices(kind='input')['name'])"
   undo: {python} -m pip uninstall -y sounddevice
3. Get uv (it fetches the Python version Kyutai's code needs, 3.12, without touching the system)
   do: {python} -m pip install uv
   check: {python} -m uv --version
   undo: {python} -m pip uninstall -y uv
4. Make a separate Python 3.12 env for the speech model (in ~/.autogod/kyutai)
   do: {python} -m uv venv --seed --python 3.12 {venvdir:kyutai}
   check: {venv:kyutai} -m pip --version
   undo: {python} -m autogod_code.voice remove
5. Install PyTorch with CUDA into it (about 4.5 GB)
   do: {venv:kyutai} -m pip install torch==2.9.1 --index-url https://download.pytorch.org/whl/cu128
   check: {venv:kyutai} -c "import torch; assert torch.cuda.is_available(), 'PyTorch cannot see the GPU'"
6. Install Kyutai's speech code (moshi)
   do: {venv:kyutai} -m pip install moshi==0.2.13
   check: {venv:kyutai} -c "from moshi.models import loaders, LMGen"
7. Download the speech model (kyutai/stt-1b-en_fr, 2.3 GB)
   do: {venv:kyutai} -c "from huggingface_hub import snapshot_download; snapshot_download('kyutai/stt-1b-en_fr')"
   check: {venv:kyutai} -c "from huggingface_hub import snapshot_download; snapshot_download('kyutai/stt-1b-en_fr', local_files_only=True)"
   undo: {python} -m autogod_code.voice forget-model
8. Start the speech server and test it (the first start takes about 30 seconds)
   check: {python} -m autogod_code.voice test
