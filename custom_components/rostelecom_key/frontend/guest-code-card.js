class RostelecomGuestCodeCard extends HTMLElement {
  setConfig() {
    if (this.shadowRoot) return;
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        ha-card { padding: 16px; }
        header { display: flex; align-items: center; justify-content: space-between; gap: 8px; margin: 0 0 12px; }
        h2 { font: inherit; font-weight: 600; margin: 0; }
        output { display: block; font-size: 1.5rem; font-weight: 600; letter-spacing: .08em; }
        p { color: var(--secondary-text-color); margin: 8px 0 0; }
        .camera { margin: 0 0 12px; }
        .camera img {
          display: block; width: 100%; aspect-ratio: 16 / 9; object-fit: contain;
          border-radius: 10px; background: var(--secondary-background-color);
        }
        .camera p { margin: 0; }
        footer, .code-actions { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
        textarea {
          box-sizing: border-box; width: 100%; margin-top: 8px; padding: 8px; resize: vertical;
          font: inherit; color: var(--primary-text-color); background: var(--secondary-background-color);
          border: 1px solid var(--divider-color); border-radius: 8px;
        }
        #transfer-status:empty { display: none; }
        [hidden] { display: none !important; }
        button {
          padding: 8px 12px; min-height: 44px; border-radius: 10px; font: inherit;
          color: var(--primary-text-color); background: var(--secondary-background-color);
          border: 1px solid var(--divider-color); cursor: pointer;
        }
        button:disabled { opacity: 0.55; cursor: default; }
      </style>
      <ha-card>
        <header>
          <h2>Домофон</h2>
          <button id="camera-toggle" type="button" aria-controls="camera-preview"
            aria-expanded="false" hidden>Показать камеру</button>
        </header>
        <div id="camera-preview" class="camera" hidden>
          <img alt="Изображение с камеры подъезда" hidden>
          <p role="status">Подключение камеры…</p>
        </div>
        <output aria-label="Гостевой код" hidden></output>
        <p id="status" role="status"></p>
        <div class="code-actions" hidden>
          <button id="copy" type="button">Скопировать код</button>
          <button id="share" type="button">Поделиться</button>
        </div>
        <textarea id="manual-copy" aria-label="Текст для копирования" rows="2" readonly hidden></textarea>
        <p id="transfer-status" role="status"></p>
        <footer hidden>
          <button id="open" type="button">Открыть подъезд</button>
          <button id="rotate" type="button">Создать гостевой код</button>
        </footer>
      </ha-card>`;
    this.output = this.shadowRoot.querySelector("output");
    this.status = this.shadowRoot.querySelector("#status");
    this.controls = this.shadowRoot.querySelector("footer");
    this.openButton = this.shadowRoot.querySelector("#open");
    this.rotateButton = this.shadowRoot.querySelector("#rotate");
    this.codeActions = this.shadowRoot.querySelector(".code-actions");
    this.manualCopy = this.shadowRoot.querySelector("#manual-copy");
    this.transferStatus = this.shadowRoot.querySelector("#transfer-status");
    this.cameraToggle = this.shadowRoot.querySelector("#camera-toggle");
    this.cameraBox = this.shadowRoot.querySelector(".camera");
    this.cameraImage = this.cameraBox.querySelector("img");
    this.cameraStatus = this.cameraBox.querySelector("p");
    this.cameraToggle.addEventListener("click", () => {
      this.cameraRequested = !this.cameraRequested;
      this.updateCamera();
    });
    this.shadowRoot.querySelector("#copy").addEventListener("click", () => this.copyCode());
    this.shadowRoot.querySelector("#share").addEventListener("click", () => this.shareCode());
    this.openButton.addEventListener("click", () => {
      if (window.confirm("Открыть подъездную дверь?")) this.run("open");
    });
    this.rotateButton.addEventListener("click", () => {
      if (window.confirm("Создать новый гостевой код? Прежний код для этой двери перестанет действовать.")) {
        this.run("rotate");
      }
    });
    this.updateAccess();
    this.observeCamera();
  }

  set hass(value) {
    const accessChanged = this.hassInstance?.user?.is_admin !== value?.user?.is_admin;
    this.hassInstance = value;
    if (accessChanged) this.updateAccess();
  }

  connectedCallback() {
    this.updateAccess();
    this.timer = window.setInterval(() => this.run("status"), 60_000);
    this.expiryTimer = window.setInterval(() => {
      if (this.guestCode && this.guestCode.expiry <= Date.now()) this.renderCode({});
    }, 1_000);
    this.onVisible = () => {
      if (document.visibilityState === "visible") this.run("status");
      this.updateCamera();
    };
    document.addEventListener("visibilitychange", this.onVisible);
    this.observeCamera();
  }

  disconnectedCallback() {
    window.clearInterval(this.timer);
    window.clearInterval(this.expiryTimer);
    document.removeEventListener("visibilitychange", this.onVisible);
    this.cameraObserver?.disconnect();
    this.cameraObserver = null;
    this.cameraInView = false;
    this.cameraRequested = false;
    this.stopCamera();
    if (this.output) this.renderCode({});
  }

  updateAccess() {
    if (!this.status) return;
    const admin = this.hassInstance?.user?.is_admin === true;
    this.controls.hidden = !admin;
    if (!admin) {
      this.renderCode({}, "Доступно администраторам Home Assistant");
    } else if (this.isConnected) {
      this.run("status");
    }
    this.updateCamera();
  }

  observeCamera() {
    if (!this.isConnected || !this.cameraBox || this.cameraObserver) return;
    this.cameraObserver = new IntersectionObserver(([entry]) => {
      this.cameraInView = entry.isIntersecting;
      this.updateCamera();
    });
    this.cameraObserver.observe(this);
  }

  updateCamera() {
    if (!this.cameraBox) return;
    const admin = this.hassInstance?.user?.is_admin === true;
    if (!admin || !this.isConnected || this.cameraInView === false || document.visibilityState !== "visible") {
      this.cameraRequested = false;
    }
    const open = this.cameraRequested === true;
    this.cameraToggle.hidden = !admin;
    this.cameraToggle.textContent = open ? "Скрыть камеру" : "Показать камеру";
    this.cameraToggle.setAttribute("aria-expanded", String(open));
    this.cameraBox.hidden = !open;
    if (!open) {
      this.stopCamera();
      return;
    }
    if (this.cameraSession || this.cameraRetry) return;
    this.startCamera();
  }

  async startCamera() {
    const session = {};
    this.cameraSession = session;
    this.showCameraStatus("Подключение камеры…");
    try {
      session.unsubscribe = await this.hassInstance.connection.subscribeMessage((event) => {
        if (this.cameraSession !== session) return;
        if (event.image) {
          this.cameraImage.src = `data:image/jpeg;base64,${event.image}`;
          this.cameraImage.hidden = false;
          this.cameraStatus.hidden = true;
        } else {
          this.showCameraStatus(event.message || "Камера недоступна");
          if (event.closed) this.retryCamera(session);
        }
      }, { type: "rostelecom_key/subscribe_camera" });
      if (this.cameraSession !== session) await session.unsubscribe();
    } catch (error) {
      if (this.cameraSession !== session) return;
      this.showCameraStatus(error?.message || "Камера недоступна");
      this.retryCamera(session);
    }
  }

  showCameraStatus(message) {
    this.cameraImage.hidden = true;
    this.cameraImage.removeAttribute("src");
    this.cameraStatus.hidden = false;
    this.cameraStatus.textContent = message;
  }

  retryCamera(session) {
    this.cameraSession = null;
    this.unsubscribeCamera(session);
    this.cameraRetry = window.setTimeout(() => {
      this.cameraRetry = null;
      this.updateCamera();
    }, 30_000);
  }

  unsubscribeCamera(session) {
    if (session?.unsubscribe) Promise.resolve(session.unsubscribe()).catch(() => {});
  }

  stopCamera() {
    window.clearTimeout(this.cameraRetry);
    this.cameraRetry = null;
    const session = this.cameraSession;
    this.cameraSession = null;
    this.unsubscribeCamera(session);
    if (this.cameraImage) this.showCameraStatus("Подключение камеры…");
  }

  renderCode(result, message) {
    const expiry = Date.parse(result.expires_at);
    const visible = Boolean(result.code && expiry > Date.now());
    if (!visible || this.guestCode?.value !== result.code || this.guestCode?.expiry !== expiry) {
      this.guestCode = visible ? { value: result.code, expiry } : null;
      this.clearCopyFeedback();
    }
    this.output.hidden = !visible;
    this.codeActions.hidden = !visible;
    this.output.textContent = visible ? result.code : "";
    this.rotateButton.textContent = visible ? "Обновить гостевой код" : "Создать гостевой код";
    if (visible) {
      this.status.textContent = message || this.expiryText(expiry);
    } else {
      this.status.textContent = message || "Активного гостевого кода для двери пока нет";
    }
  }

  expiryText(expiry) {
    const format = new Intl.DateTimeFormat("ru", {
      dateStyle: "short", timeStyle: "short", timeZone: this.hassInstance.config.time_zone,
    });
    return `Действует до ${format.format(expiry)}`;
  }

  activeCode() {
    const code = this.guestCode;
    if (this.isConnected && this.hassInstance?.user?.is_admin && code && code.expiry > Date.now()) {
      return code;
    }
    return null;
  }

  clearCopyFeedback() {
    this.manualCopy.hidden = true;
    this.manualCopy.value = "";
    this.transferStatus.textContent = "";
  }

  copyCode() {
    const code = this.activeCode();
    if (code) return this.copyText(code, code.value, "Код скопирован");
  }

  async shareCode() {
    const code = this.activeCode();
    if (!code) return;
    this.clearCopyFeedback();
    const title = "Гостевой код домофона";
    const text = `${title}: ${code.value}\n${this.expiryText(code.expiry)}`;
    if (navigator.share) {
      try {
        await navigator.share({ title, text });
        return;
      } catch (error) {
        if (error?.name === "AbortError") return;
      }
    }
    if (this.activeCode() === code) {
      await this.copyText(code, text, "Текст для отправки скопирован");
    }
  }

  async copyText(code, text, success) {
    this.clearCopyFeedback();
    if (navigator.clipboard?.writeText) {
      try {
        await navigator.clipboard.writeText(text);
        if (this.activeCode() === code) this.transferStatus.textContent = success;
        return;
      } catch {
        if (this.activeCode() !== code) return;
      }
    }

    const trigger = this.shadowRoot.activeElement;
    this.manualCopy.value = text;
    this.manualCopy.hidden = false;
    this.manualCopy.focus();
    this.manualCopy.select();
    let copied = false;
    try {
      copied = document.execCommand("copy");
    } catch {
      // Leave the selected text available for the system copy menu.
    }
    if (copied) {
      this.clearCopyFeedback();
      this.transferStatus.textContent = success;
      trigger?.focus();
    } else {
      this.transferStatus.textContent = "Скопируйте выделенный текст через меню телефона или браузера";
    }
  }

  async run(operation) {
    if (!this.isConnected || !this.status || !this.hassInstance?.user?.is_admin || this.busy) return;
    this.busy = true;
    this.openButton.disabled = true;
    this.rotateButton.disabled = true;
    if (operation === "rotate") this.renderCode({}, "Ростелеком выпускает новый код…");
    try {
      const result = await this.hassInstance.callWS({ type: "rostelecom_key/guest_card", operation });
      if (!this.isConnected || !this.hassInstance?.user?.is_admin) return;
      if (operation === "open") {
        this.status.textContent = "Команда на открытие отправлена";
      } else {
        this.renderCode(result);
      }
    } catch (error) {
      if (this.isConnected && this.hassInstance?.user?.is_admin) {
        this.renderCode({}, error?.message || "Ростелеком не подтвердил запрос");
      }
    } finally {
      this.busy = false;
      this.openButton.disabled = false;
      this.rotateButton.disabled = false;
    }
  }

  getCardSize() {
    return 3;
  }

  getGridOptions() {
    return { columns: 12, rows: "auto", min_columns: 6 };
  }
}

customElements.define("rostelecom-guest-code-card", RostelecomGuestCodeCard);
