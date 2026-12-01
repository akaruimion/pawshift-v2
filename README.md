# PawShift V2

PawShift turns uploaded dog videos into an activity timeline and recording journal. It can compare new observations with comparable earlier days for the same dog and show evidence when a behavior is flagged.

## Run on Windows

Install Python 3.14 and start [Ollama](https://ollama.com/). From the repository folder in PowerShell, run:

```powershell
py -3.14 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
ollama pull qwen3-vl:4b-instruct-q4_K_M
.\.venv\Scripts\python.exe presentation_app.py
```

Open [PawShift on localhost](http://127.0.0.1:8765/). Enter or select a dog profile, upload a short video, and choose **Understand my dog's day**. If a PawShift server is already running on port 8765, use the existing browser page.

For a real comparison, use verified recording times and comparable recordings from the same dog and camera. At least three eligible prior days are required. **Compare with an example routine** uses labeled fictional prior days and real observations from the uploaded clip.

## How it works

- OpenCV samples ordered frames. Qwen3-VL interprets those samples through local Ollama.
- PawShift validates the observations and applies a rule-based rarity check to eligible earlier days.
- SQLite stores the profiles, results and evidence locally. The first run creates the database as needed.
- The dashboard shows the saved report, and PawTalk answers questions using the selected recording.

Sampling can miss actions between frames. This prototype reports visible activities and retrospective findings from uploaded footage.

## Check the app

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The tests generate small synthetic videos in a temporary directory and use mocked model responses to test the upload, comparison and reporting workflow.

GitHub hosts this source. Running video analysis requires the Python backend and Ollama on the local machine.
