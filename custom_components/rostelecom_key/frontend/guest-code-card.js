class RostelecomGuestCodeCard extends HTMLElement {
  setConfig() {
    if (this.shadowRoot) return;
    this.attachShadow({ mode: "open" });
    this.shadowRoot.innerHTML = `
      <style>
        ha-card { padding: 16px; }
        h2 { font: inherit; font-weight: 600; margin: 0 0 12px; }
        output { display: block; font-size: 1.5rem; font-weight: 600; letter-spacing: .08em; }
        p { color: var(--secondary-text-color); margin: 8px 0 0; }
        footer { display: flex; flex-wrap: wrap; gap: 8px; margin-top: 12px; }
        [hidden] { display: none; }
        button {
          padding: 8px 12px; min-height: 44px; border-radius: 10px; font: inherit;
          color: var(--primary-text-color); background: var(--secondary-background-color);
          border: 1px solid var(--divider-color); cursor: pointer;
        }
        button:disabled { opacity: 0.55; cursor: default; }
      </style>
      <ha-card>
        <h2>Домофон</h2>
        <output aria-label="Гостевой код" hidden></output>
        <p id="status" role="status"></p>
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
    this.openButton.addEventListener("click", () => {
      if (window.confirm("Открыть подъездную дверь?")) this.run("open");
    });
    this.rotateButton.addEventListener("click", () => {
      if (window.confirm("Создать новый гостевой код? Прежний код для этой двери перестанет действовать.")) {
        this.run("rotate");
      }
    });
    this.updateAccess();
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
      if (this.expiry && this.expiry <= Date.now()) this.renderCode({});
    }, 1_000);
    this.onVisible = () => {
      if (document.visibilityState === "visible") this.run("status");
    };
    document.addEventListener("visibilitychange", this.onVisible);
  }

  disconnectedCallback() {
    window.clearInterval(this.timer);
    window.clearInterval(this.expiryTimer);
    document.removeEventListener("visibilitychange", this.onVisible);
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
  }

  renderCode(result, message) {
    const expiry = Date.parse(result.expires_at);
    const visible = Boolean(result.code && expiry > Date.now());
    this.expiry = visible ? expiry : null;
    this.output.hidden = !visible;
    this.output.textContent = visible ? result.code : "";
    this.rotateButton.textContent = visible ? "Обновить гостевой код" : "Создать гостевой код";
    if (visible) {
      const format = new Intl.DateTimeFormat("ru", {
        dateStyle: "short", timeStyle: "short", timeZone: this.hassInstance.config.time_zone,
      });
      this.status.textContent = message || `Действует до ${format.format(expiry)}`;
    } else {
      this.status.textContent = message || "Активного гостевого кода для двери пока нет";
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
    return 2;
  }

  getGridOptions() {
    return { columns: 12, rows: 3, min_columns: 6 };
  }
}

customElements.define("rostelecom-guest-code-card", RostelecomGuestCodeCard);
