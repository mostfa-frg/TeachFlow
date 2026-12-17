const $ = (id) => document.getElementById(id);
const inform = (text) => ($("status").textContent = text);
let started, blob, player, recipient, ticket, recorder, timer, context;
const inputs = [];
const release = () => {
  clearInterval(timer);
  inputs.splice(0).forEach((s) => s.getTracks().forEach((t) => t.stop()));
  context?.close();
  context = null;
};
const stop = () => {
  if (recorder?.state === "recording") recorder.stop();
};
$("stop").onclick = stop;
$("consent").onchange = () => {
  $("start").disabled = !$("consent").checked;
};
$("start").onclick = async () => {
  if (!$("consent").checked) return;
  $("start").disabled = $("consent").disabled = $("mic").disabled = true;
  try {
    // Chrome requires a video track for the picker. No video is connected to the recorder.
    const tab = await navigator.mediaDevices.getDisplayMedia({
      video: { displaySurface: "browser" },
      audio: { suppressLocalAudioPlayback: false },
      selfBrowserSurface: "exclude",
      surfaceSwitching: "exclude",
      systemAudio: "exclude",
    });
    inputs.push(tab);
    const video = tab.getVideoTracks()[0];
    if (
      video.getSettings().displaySurface !== "browser" ||
      !tab.getAudioTracks().length
    )
      throw Error("Choose a browser tab and enable Share tab audio.");
    video.enabled = false;
    context = new AudioContext();
    await context.resume();
    const mixed = context.createMediaStreamDestination();
    context.createMediaStreamSource(tab).connect(mixed);
    if ($("mic").checked) {
      const mic = await navigator.mediaDevices.getUserMedia({
        audio: { echoCancellation: true },
      });
      inputs.push(mic);
      context.createMediaStreamSource(mic).connect(mixed);
    }
    recorder = new MediaRecorder(mixed.stream, {
      mimeType: "audio/webm;codecs=opus",
      audioBitsPerSecond: 48000,
    });
    const parts = [];
    let bytes = 0;
    recorder.ondataavailable = (e) => {
      parts.push(e.data);
      bytes += e.data.size;
      if (bytes > 47500000) stop();
    };
    recorder.onstop = () => {
      release();
      blob = new Blob(parts, { type: "audio/webm" });
      parts.length = 0;
      $("stop").hidden = true;
      $("preview").hidden = false;
      player = URL.createObjectURL(blob);
      document.querySelector("audio").src = player;
      inform("Stopped · " + (blob.size / 1e6).toFixed(1) + " MB in this tab.");
    };
    for (const track of tab.getTracks()) track.onended = stop;
    if (video.readyState === "ended")
      throw Error("Sharing ended before recording could start.");
    recorder.start(1000);
    started = new Date();
    $("start").hidden = true;
    $("stop").hidden = false;
    inform("Recording · 0 seconds");
    timer = setInterval(() => {
      const seconds = Math.floor((Date.now() - started) / 1000);
      inform(
        "Recording · " + Math.floor(seconds / 60) + "m " + (seconds % 60) + "s",
      );
      if (seconds >= 7195) stop();
    }, 1000);
  } catch (error) {
    release();
    inform(error.message);
    $("start").disabled = $("consent").disabled = $("mic").disabled = false;
  }
};
$("discard").onclick = () => {
  ticket = null;
  blob = null;
  URL.revokeObjectURL(player);
  window.close();
};
$("send").onclick = async () => {
  ticket = crypto.randomUUID();
  const dest = await chrome.tabs.create({
    url:
      "http://127.0.0.1:8000/account#capture=" +
      chrome.runtime.id +
      "&ticket=" +
      ticket,
  });
  recipient = dest.id;
};
chrome.runtime.onMessageExternal.addListener((msg, sender, respond) => {
  if (
    !ticket ||
    msg.ticket !== ticket ||
    sender.tab?.id !== recipient ||
    sender.frameId !== 0 ||
    sender.url.split("#")[0] !== "http://127.0.0.1:8000/account"
  )
    return;
  if (msg.done) {
    ticket = null;
    respond({ ok: true });
    inform("Transferred. Discard this copy when ready.");
    return;
  }
  if (
    !Number.isInteger(msg.offset) ||
    msg.offset < 0 ||
    msg.offset >= blob.size
  )
    return;
  const reader = new FileReader();
  reader.onload = () =>
    respond({
      started: started.toISOString(),
      size: blob.size,
      data: reader.result.split(",")[1],
    });
  reader.readAsDataURL(blob.slice(msg.offset, msg.offset + 512000));
  return true;
});
