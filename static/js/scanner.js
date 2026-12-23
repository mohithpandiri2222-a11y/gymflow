(function () {
  const video = document.getElementById("qrVideo");
  const startBtn = document.getElementById("startCameraBtn");
  const torchBtn = document.getElementById("torchBtn");
  const stopBtn = document.getElementById("stopCameraBtn");
  const manualForm = document.getElementById("manualScanForm");
  const tokenInput = document.getElementById("manualTokenInput");
  const resultBox = document.getElementById("scanResultBox");
  const cameraStatus = document.getElementById("cameraStatus");
  const csrfToken = window.GYMFLOW_CSRF || "";

  let stream = null;
  let videoTrack = null;
  let torchOn = false;
  let scanning = false;
  let scanBusy = false;
  let lastScanned = "";
  let lastScanAt = 0;
  let scanTimer = null;
  const canvas = document.createElement("canvas");
  const ctx = canvas.getContext("2d", { willReadFrequently: true });

  function renderResult(data) {
    let cls = "result-invalid_qr";
    let heading = "INVALID QR";
    if (data.result === "recorded") {
      cls = data.validation_status === "expiring_soon" ? "result-expiring_soon" : (data.validation_status === "expired_override" ? "result-expired" : "result-active");
      heading = data.status_label || "RECORDED";
    } else if (data.result === "duplicate_scan") {
      cls = "result-duplicate_scan";
      heading = "ALREADY CHECKED IN";
    } else if (data.result === "pending_payment") {
      cls = "result-expired";
      heading = "PENDING PAYMENT";
    } else if (data.result === "expired") {
      cls = "result-expired";
      heading = "EXPIRED";
    } else if (data.result === "revoked_qr") {
      cls = "result-expired";
      heading = "PASS REVOKED";
    }

    const overrideHtml = (data.result === "expired" && data.can_override)
      ? `<div style="margin-top:14px;">
           <button type="button" class="btn btn-danger btn-sm" id="overrideBtn">Authorize Expired Entry Override</button>
         </div>`
      : "";

    const memberHtml = data.member_name ? `
      <div style="margin-top:12px; display:grid; grid-template-columns:1fr 1fr; gap:8px; font-size:13.5px;">
        <div><strong>Member:</strong> ${escapeHtml(data.member_name)}</div>
        <div><strong>Member ID:</strong> ${escapeHtml(data.member_code || "")}</div>
        <div><strong>Plan:</strong> ${escapeHtml(data.plan_name || "")}</div>
        <div><strong>Days Remaining:</strong> ${data.days_remaining ?? 0}</div>
        <div><strong>Expiry Date:</strong> ${escapeHtml(data.expiry_date || "N/A")}</div>
        <div><strong>Status:</strong> ${escapeHtml(data.status_label || "")}</div>
      </div>` : "";

    resultBox.innerHTML = `
      <div class="scan-result ${cls}">
        <h2 style="font-size:22px; font-weight:800; margin-bottom:4px;">${escapeHtml(heading)}</h2>
        <p style="font-weight:600;">${escapeHtml(data.message || "")}</p>
        ${memberHtml}
        ${overrideHtml}
      </div>`;

    const overrideBtn = document.getElementById("overrideBtn");
    if (overrideBtn && data._token) {
      overrideBtn.addEventListener("click", () => {
        const reason = prompt("Enter reason for authorized expired entry override:");
        if (reason !== null) {
          submitToken(data._token, "override", true, reason);
        }
      });
    }
  }

  function escapeHtml(str) {
    return String(str).replace(/[&<>"']/g, s => ({ "&": "&amp;", "<": "&lt;", ">": "&gt;", '"': "&quot;", "'": "&#39;" }[s]));
  }

  async function submitToken(token, source, overrideExpired = false, overrideReason = "") {
    if (!token) return;
    try {
      const resp = await fetch("/admin/api/scan", {
        method: "POST",
        headers: {
          "Content-Type": "application/json",
          "X-CSRF-Token": csrfToken,
        },
        body: JSON.stringify({
          qr_token: token,
          scan_source: source,
          override_expired: overrideExpired,
          override_reason: overrideReason,
        }),
      });
      const data = await resp.json();
      data._token = token;
      renderResult(data);
      if (navigator.vibrate) {
        if (data.result === "recorded") navigator.vibrate(70);
        else if (data.result === "expired" || data.result === "pending_payment" || data.result === "invalid_qr") navigator.vibrate([80, 50, 80]);
      }
    } catch (err) {
      renderResult({ result: "invalid_qr", message: "Network error validating QR token." });
    }
  }

  async function handleDecodedValue(raw) {
    const cleaned = (raw || "").trim();
    const now = Date.now();
    if (!cleaned || scanBusy || (cleaned === lastScanned && now - lastScanAt <= 4000)) return;
    lastScanned = cleaned;
    lastScanAt = now;
    scanBusy = true;
    try {
      await submitToken(cleaned, "qr_camera");
    } finally {
      scanBusy = false;
    }
  }

  async function scanLoopNative(detector) {
    if (!scanning || !video) return;
    try {
      const codes = await detector.detect(video);
      if (codes && codes.length > 0) {
        await handleDecodedValue(codes[0].rawValue);
      }
    } catch (_) {}
    if (scanning) scanTimer = setTimeout(() => scanLoopNative(detector), 150);
  }

  async function scanLoopJsQR() {
    if (!scanning || !video) return;
    if (video.readyState >= video.HAVE_ENOUGH_DATA && video.videoWidth > 0 && video.videoHeight > 0) {
      try {
        // Scale down very large frames for fast responsive decoding
        const maxW = 720;
        const scale = video.videoWidth > maxW ? maxW / video.videoWidth : 1;
        canvas.width = Math.floor(video.videoWidth * scale);
        canvas.height = Math.floor(video.videoHeight * scale);
        ctx.drawImage(video, 0, 0, canvas.width, canvas.height);
        const img = ctx.getImageData(0, 0, canvas.width, canvas.height);
        const code = window.jsQR(img.data, img.width, img.height, { inversionAttempts: "attemptBoth" });
        if (code && code.data) {
          await handleDecodedValue(code.data);
        }
      } catch (_) {}
    }
    if (scanning) scanTimer = setTimeout(scanLoopJsQR, 150);
  }

  async function startCamera() {
    if (!navigator.mediaDevices || !navigator.mediaDevices.getUserMedia) {
      cameraStatus.textContent = "Camera API unavailable in this browser. Use manual token entry below.";
      return;
    }
    try {
      stream = await navigator.mediaDevices.getUserMedia({ video: { facingMode: { ideal: "environment" } } });
      videoTrack = stream.getVideoTracks()[0] || null;
      torchOn = false;
      if (torchBtn && videoTrack && typeof videoTrack.getCapabilities === "function") {
        const caps = videoTrack.getCapabilities();
        if (caps && caps.torch) {
          torchBtn.style.display = "inline-flex";
          torchBtn.textContent = "Torch Off";
        } else {
          torchBtn.style.display = "none";
        }
      }
      video.srcObject = stream;
      await video.play();
      scanning = true;
      startBtn.style.display = "none";
      stopBtn.style.display = "inline-flex";
      if ("BarcodeDetector" in window) {
        cameraStatus.textContent = "Camera active — point member QR pass at the lens.";
        const detector = new BarcodeDetector({ formats: ["qr_code"] });
        scanLoopNative(detector);
      } else if (typeof window.jsQR === "function") {
        cameraStatus.textContent = "Camera active (jsQR decoder) — hold member QR steady in front of the lens.";
        scanLoopJsQR();
      } else {
        cameraStatus.textContent = "QR decoder unavailable. Paste/scan via USB scanner below.";
      }
    } catch (err) {
      cameraStatus.textContent = "Camera permission denied or unavailable. Use manual token entry below.";
    }
  }

  function stopCamera() {
    scanning = false;
    if (scanTimer) {
      clearTimeout(scanTimer);
      scanTimer = null;
    }
    if (stream) {
      stream.getTracks().forEach(t => t.stop());
      stream = null;
    }
    videoTrack = null;
    torchOn = false;
    if (torchBtn) torchBtn.style.display = "none";
    if (video) video.srcObject = null;
    startBtn.style.display = "inline-flex";
    stopBtn.style.display = "none";
    cameraStatus.textContent = "Camera stopped.";
  }

  async function toggleTorch() {
    if (!videoTrack || !torchBtn) return;
    try {
      torchOn = !torchOn;
      await videoTrack.applyConstraints({ advanced: [{ torch: torchOn }] });
      torchBtn.textContent = torchOn ? "Torch On" : "Torch Off";
      torchBtn.classList.toggle("btn-lime", torchOn);
      torchBtn.classList.toggle("btn-outline", !torchOn);
    } catch (_) {
      torchOn = false;
      torchBtn.style.display = "none";
    }
  }

  if (startBtn) startBtn.addEventListener("click", startCamera);
  if (torchBtn) torchBtn.addEventListener("click", toggleTorch);
  if (stopBtn) stopBtn.addEventListener("click", stopCamera);
  if (manualForm) {
    manualForm.addEventListener("submit", (e) => {
      e.preventDefault();
      const val = tokenInput.value.trim();
      if (val) {
        submitToken(val, "manual_token");
        tokenInput.value = "";
        tokenInput.focus();
      }
    });
  }
})();
