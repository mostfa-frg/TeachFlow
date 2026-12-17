"""Real browser MediaRecorder, playback transfer, and local Whisper. Fake chooser and extension messaging."""

import base64
import subprocess
from pathlib import Path


def check_capture(page, url):
    root = Path("extension")
    recorder = page.context.browser.new_page()
    recorder.on("pageerror", lambda e: print("Recorder error", e))
    recorder.route(
        "http://localhost/fixture/*",
        lambda r: r.fulfill(path=root / r.request.url.split("/")[-1]),
    )
    recorder.add_init_script(
        """window.chrome ||= {};window.chrome.runtime={id:"a".repeat(32),onMessageExternal:{addListener(fn){window.listener=fn}}};window.chrome.tabs={create:async({url})=>{window.locationTransfer=url.split("#")[1];return {id:1}}};"""
    )
    recorder.goto("http://localhost/fixture/capture.html")
    speech = subprocess.check_output(
        [
            "ffmpeg",
            "-loglevel",
            "error",
            "-f",
            "lavfi",
            "-i",
            "flite=text='Today we will learn how to use functions in Python. A function takes an input and returns an output.':voice=slt",
            "-f",
            "wav",
            "pipe:1",
        ]
    )
    recorder.evaluate(
        """encoded=>{
      navigator.mediaDevices.getDisplayMedia=async()=>{
        const ctx=new AudioContext();
        await ctx.resume();
        const sound=ctx.createMediaStreamDestination();
        const src=ctx.createBufferSource();
        src.buffer=await ctx.decodeAudioData(Uint8Array.from(atob(encoded),c=>c.charCodeAt(0)).buffer);
        src.connect(sound);
        window.fixture={src,ctx,sound};
        src.onended=()=>document.querySelector('#stop').click();
        src.start(ctx.currentTime+.4);
        const stream=document.createElement('canvas').captureStream();
        stream.getVideoTracks()[0].getSettings=()=>({displaySurface:'browser'});
        stream.addTrack(sound.stream.getAudioTracks()[0]);
        return stream;
      };
    }""",
        base64.b64encode(speech).decode(),
    )
    recorder.check("#consent")
    recorder.click("#start")
    recorder.wait_for_selector("#send")
    recorder.click("#send")
    fragment = recorder.evaluate("locationTransfer")
    page.expose_function(
        "captureMessage",
        lambda msg: recorder.evaluate(
            """msg=>new Promise(resolve=>listener(msg,{tab:{id:1},frameId:0,url:'http://127.0.0.1:8000/account'},resolve))""",
            msg,
        ),
    )
    page.add_init_script(
        "window.chrome ||= {};window.chrome.runtime={sendMessage:(_,msg)=>window.captureMessage(msg)}"
    )
    page.goto(url + "account#" + fragment)
    page.get_by_text("Transcribe locally", exact=True).click()
    notes = page.get_by_label("Transcript (WebVTT)")
    notes.wait_for(timeout=35000)
    assert "function" in notes.input_value().lower()
    page.get_by_role("combobox", name="Course and group").first.select_option(index=1)
    page.get_by_role("combobox", name="Session", exact=True).first.select_option(index=1)
    page.get_by_text("Analyze and open debrief", exact=True).click()
    page.wait_for_selector("#approve-review")
    assert "TeachFlow Capture" in page.locator(".debrief").inner_text()
    recorder.close()
