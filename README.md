<<<<<<< HEAD
# EZ Cam (v1 + detection Phase 3)
Own stack: `go2rtc` (camera, once) + `recorder` + `detector` + `clipper` + `web` (dashboard, port 8091).

## Run (laptop terminal)
    cd "/home/lenovo/Downloads/Casa OS/EzCam/EzCam - Program files"
    sudo bash setup.sh
Asks for the camera password and a new screen password, builds, starts. Open http://192.168.29.135:8091

## Daily use
| Task | Command (in this folder) |
|---|---|
| Status | `sudo docker compose ps` |
| Logs | `sudo docker compose logs --tail 50 recorder` (or `detector`, `clipper`, `web`, `go2rtc`) |
| Stop (files are finalized) | `sudo docker compose stop` |
| Start again | `sudo docker compose start` |
| Apply code changes | `sudo bash setup.sh` |
| Change passwords | `sudo bash setup.sh --reset` |
| Health report (changes nothing) | `sudo bash diagnose.sh` |
| Sound check (changes nothing) | `sudo bash audiocheck.sh` |
| Return to the pre-detector version | `sudo bash rollback.sh` |

## Behaviour
- START/STOP is remembered across restarts and reboots. First run: OFF.
- Keeps 2 recorded days including today. Day 1 is deleted once day 3 is really recording, after that day's clips are cut.
- No file locking: copy or download anything you want to keep.
- Free space below 20 GB: recording pauses (nothing deleted early), resumes at 25 GB.
- Full recordings: `FootageStorage/YYYY-MM-DD/recordings/HH-MM-SS_to_HH-MM-SS.mp4`, cut on the clock hour. Active file ends `_to_recording`. Files from older versions move into `recordings/` automatically.
- ffmpeg errors: `/DATA/AppData/ezcam/data/ffmpeg.log`.

## Detection (events, clips, retention, daily summary)
- Kinds: person, vehicle (only while moving; includes bicycles), cat, dog, bird. Motion without a confirmed kind: `unsure-object`.
- An event ends after 30 s without activity, splits at 5 min.
- Clips: `FootageStorage/YYYY-MM-DD/detection/HH-MM-SS_label.mp4` (event start time + label, e.g. `14-44-38_person.mp4`, `17-02-11_unsure-object.mp4`), 10 s before and 20 s after the event. The `clipper` waits until the hourly recording holding the event is finished, so a clip can appear up to about an hour later.
- Clips are copies of the recording (no re-encoding, sound kept). Start and end can shift by up to one keyframe interval.
- Retention (event day = day 1): full recordings 2 days; unsure or unreviewed clips 5 days; confirmed or reviewed clips 10 days; clips marked False alarm are deleted at once; nothing stays beyond 10 days. Age-based deletion runs only while recording works and the date looks right. A day's full video is kept until its clips are cut (at most 4 days).
- Confirmed: 3 or more strong matches spread over at least 0.8 s. A motionless person or animal keeps an event open for up to 2 min.
- Review labels are saved; they do not train the detector.
- Review data: `/DATA/AppData/ezcam/data/detect/`, removed together with its clip under the rules above.
- Summary tab and `summary.txt` in each day folder list when each kind was detected (events under 5 minutes apart merge; false alarms left out).
- Tests: `PYTHONPATH=app python3 test_rules.py` (needs numpy and OpenCV), `python3 test_clipper.py` (needs ffmpeg)

## Full stop and old app
Pre-detector version: `sudo bash rollback.sh` (moves recordings back into the day folders; clips stay in `detection/`). To leave EZ Cam entirely: `sudo docker compose down`, then start the old go2rtc app in CasaOS. Footage is untouched.
Full removal also: `sudo rm -rf /DATA/AppData/ezcam` (deletes saved passwords and settings).

## Limits
- LAN only, plain HTTP. Do not port-forward.
- Screen password is stored as plain text in an admin-only file (`web.env`).
- This code folder is writable by anyone with access to the Samba share, and `setup.sh` runs as admin. Restrict the share.
- Camera IP changed: `sudo bash set-camera-ip.sh NEW_IP`. Better: reserve the camera address in the router. Laptop IP changes: edit `docker-compose.yml`.
=======
# EZviz-detection-and-recording-docker
Self-hosted CCTV with motion review using ezviz ip camera and rtsp via local network
>>>>>>> e3a070553b7df440c8563e108aeff54ba20d7f12
