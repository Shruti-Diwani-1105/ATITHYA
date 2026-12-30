// Master Desktop Single Page Application Controller

const App = {
  currentUser: null,
  activeModule: "dashboard",

  init() {
    this.currentUser = ApiClient.getUser();
    const token = ApiClient.getToken();

    if (!token || !this.currentUser.user_id) {
      const renderAuthRoute = () => {
        if (window.location.hash === "#register") {
          this.renderRegister();
        } else if (window.location.hash === "#forgot-password") {
          this.renderForgotPassword();
        } else {
          this.renderLogin();
        }
      };
      renderAuthRoute();
      window.addEventListener("hashchange", () => {
        if (!ApiClient.getToken()) renderAuthRoute();
      });
    } else {
      this.activeModule = this.getDefaultModule();
      this.renderAppShell();
      socketClient.connect();
      this.setupSocketListeners();
      this.navigate(this.activeModule);
      this.refreshBillRequestsBadge();
      this.checkLicenseBanner();
      // Silently sync profile in background; keep session alive across offline restarts until logout
      ApiClient.getProfile()
        .then((profile) => {
          const prevRole = this.getUserRole();
          const updated = { ...this.currentUser, ...profile, user_id: profile.id || this.currentUser.user_id };
          this.currentUser = updated;
          ApiClient.setUser(updated);
          if (this.getUserRole() !== prevRole || !this.isModuleAllowed(this.activeModule)) {
            this.activeModule = this.isModuleAllowed(this.activeModule) ? this.activeModule : this.getDefaultModule();
            this.renderAppShell();
            this.navigate(this.activeModule);
            this.refreshBillRequestsBadge();
          }
        })
        .catch(() => {
          // Transient offline/network error keeps user logged in
        });
    }
  },

  setupSocketListeners() {
    socketClient.on("ORDER_CREATED", (data) => {
      if (this.isCashier()) return;
      this.showToast(`New Order #${data.order_number} received! (${data.table_number || data.room_number || "Takeaway"})`, "info");
      if (this.activeModule === "orders" || this.activeModule === "tables") {
        this.navigate(this.activeModule);
      }
    });

    socketClient.on("BILL_REQUESTED", (data) => {
      const destLabel = data.table_number
        ? `Table ${data.table_number}`
        : (data.room_number ? `Room ${data.room_number}` : (data.order_number || "Order"));
      const waiterLabel = data.requested_by_name || data.waiter_name || "Waiter";
      const amountLabel = data.total_paise ? ` (${this.formatPaise(data.total_paise)})` : "";
      this.showToast(`Bill transferred from ${waiterLabel}: ${destLabel}${amountLabel}`, "warning");
      this.refreshBillRequestsBadge();
      if (this.isCashier() && this.activeModule !== "billing") {
        this.showCashierTransferBanner(data);
      }
      if (this.activeModule === "tables" || this.activeModule === "billing" || this.activeModule === "orders") {
        this.navigate(this.activeModule);
      }
    });

    socketClient.on("INVOICE_GENERATED", () => {
      this.refreshBillRequestsBadge();
      if (["dashboard", "billing", "tables", "orders"].includes(this.activeModule)) {
        this.navigate(this.activeModule);
      }
    });

    socketClient.on("PAYMENT_RECORDED", () => {
      if (["dashboard", "billing", "reports"].includes(this.activeModule)) {
        this.navigate(this.activeModule);
      }
    });

    socketClient.on("ORDER_STATUS_CHANGED", () => {
      this.refreshBillRequestsBadge();
      if (this.activeModule === "billing" || this.activeModule === "tables" || this.activeModule === "orders") {
        this.navigate(this.activeModule);
      }
    });

    socketClient.on("DISH_READY", (data) => {
      if (this.isCashier()) return;
      const dest = data.table_number ? `Table ${data.table_number}` : (data.room_number ? `Room ${data.room_number}` : "Takeaway");
      const dish = data.food_item_name ? `${data.food_item_name} (x${data.quantity || 1})` : `Order #${data.order_number}`;
      this.showToast(`Dish is ready: ${dish} for ${dest}!`, "success");
      if (this.activeModule === "orders") {
        this.navigate("orders");
      }
    });

    socketClient.on("KITCHEN_ITEM_UPDATED", () => {
      if (this.isCashier()) return;
      if (this.activeModule === "orders") {
        this.navigate("orders");
      }
    });

    socketClient.on("ORDER_READY", (data) => {
      if (this.isCashier()) return;
      const dish = data.food_item_name ? `${data.food_item_name} — ` : "";
      this.showToast(`Dish is ready! ${dish}Order #${data.order_number} is READY for serving!`, "success");
      if (this.activeModule === "orders") {
        this.navigate("orders");
      }
    });

    socketClient.on("MENU_UPDATED", () => {
      if (this.activeModule === "menu") {
        this.renderMenuCatalogWorkspace({ silent: true });
      }
    });
  },

  async refreshBillRequestsBadge() {
    if (!this.currentUser?.user_id || typeof ApiClient.getBillRequests !== "function") {
      return;
    }
    try {
      const requests = await ApiClient.getBillRequests();
      const list = Array.isArray(requests) ? requests : [];
      this._pendingBillRequests = list;
      this.updateBillingBadgeCount(list.length);
    } catch {
      // Ignore transient network errors
    }
  },

  updateBillingBadgeCount(count) {
    const badge = document.getElementById("billing-requests-badge");
    if (!badge) return;
    const n = Number(count || 0);
    if (n > 0) {
      badge.textContent = String(n);
      badge.style.display = "inline-flex";
    } else {
      badge.textContent = "0";
      badge.style.display = "none";
    }
  },

  showCashierTransferBanner(data) {
    const bannerHost = document.getElementById("cashier-alert-banner");
    if (!bannerHost) return;
    const destLabel = data.table_number
      ? `Table ${data.table_number}`
      : (data.room_number ? `Room ${data.room_number}` : (data.order_number || "Order"));
    const waiterLabel = data.requested_by_name || data.waiter_name || "Waiter";
    const totalStr = data.total_paise ? ` · ${this.formatPaise(data.total_paise)}` : "";
    const settleTarget = data.room_booking_id
      ? `{ room_booking_id: '${this.escapeHtml(data.room_booking_id)}' }`
      : `{ order_id: '${this.escapeHtml(data.order_id)}' }`;
    bannerHost.innerHTML = `
      <div class="cashier-alert-banner">
        <div>
          <strong>Incoming Bill Request from ${this.escapeHtml(waiterLabel)}:</strong>
          <span>${this.escapeHtml(destLabel)} (#${this.escapeHtml(data.order_number || "")})${this.escapeHtml(totalStr)}</span>
        </div>
        <div style="display:flex; gap:8px; align-items:center;">
          <button type="button" class="btn btn-accent btn-sm" onclick="App.navigate('billing'); App.showFolioModal(${settleTarget});">Settle Now</button>
          <button type="button" class="btn btn-outline btn-sm" onclick="App.navigate('billing')">View Queue</button>
        </div>
      </div>
    `;
  },

  formatPaise(paise) {
    if (!paise) return "₹0.00";
    return `₹${(paise / 100).toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  },

  formatRupees(rupees) {
    const val = Number(rupees || 0);
    return `₹${val.toLocaleString("en-IN", { minimumFractionDigits: 2, maximumFractionDigits: 2 })}`;
  },

  formatPaymentChannelLabel(label) {
    const raw = String(label || "").replace(/_/g, " ").trim();
    if (!raw) return "Other";
    if (raw.toUpperCase() === "UPI") return "UPI";
    return raw
      .toLowerCase()
      .split(/\s+/)
      .map((w) => w.charAt(0).toUpperCase() + w.slice(1))
      .join(" ");
  },

  escapeHtml(str) {
    return String(str ?? "")
      .replace(/&/g, "&amp;")
      .replace(/</g, "&lt;")
      .replace(/>/g, "&gt;")
      .replace(/"/g, "&quot;")
      .replace(/'/g, "&#39;");
  },

  getUserInitials(name) {
    const cleaned = String(name || "").replace(/\([^)]*\)/g, "").trim();
    const parts = cleaned.split(/\s+/).filter(Boolean);
    if (parts.length === 0) return "U";
    if (parts.length === 1) return parts[0].charAt(0).toUpperCase();
    return (parts[0].charAt(0) + parts[1].charAt(0)).toUpperCase();
  },

  checkPasswordRules(password) {
    return {
      length: password.length >= 8,
      uppercase: /[A-Z]/.test(password),
      lowercase: /[a-z]/.test(password),
      number: /[0-9]/.test(password)
    };
  },

  renderPasswordRulesHtml(prefix = "rule") {
    const checkIconSvg = `
      <svg class="password-rule-icon" viewBox="0 0 16 16" fill="none" aria-hidden="true">
        <path d="M3.2 8.5L6.4 11.7L12.8 4.5" stroke="currentColor" stroke-width="1.8" stroke-linecap="round" stroke-linejoin="round"/>
      </svg>
    `;
    const rules = [
      { key: "length", label: "8+ chars" },
      { key: "uppercase", label: "Uppercase" },
      { key: "lowercase", label: "Lowercase" },
      { key: "number", label: "Number" }
    ];
    return `
      <div class="password-rules" aria-live="polite">
        ${rules.map((r) => `
          <div class="password-rule" id="${prefix}-${r.key}" data-rule="${r.key}">
            ${checkIconSvg}
            <span>${r.label}</span>
          </div>
        `).join("")}
      </div>
    `;
  },

  bindPasswordChecklist(passwordInputId, confirmInputId, confirmHintId, prefix = "rule") {
    const passwordInput = document.getElementById(passwordInputId);
    const confirmInput = document.getElementById(confirmInputId);
    const confirmHint = document.getElementById(confirmHintId);

    const updatePasswordChecklist = (highlightUnmet = false) => {
      const checks = this.checkPasswordRules(passwordInput.value);
      Object.entries(checks).forEach(([key, met]) => {
        const el = document.getElementById(`${prefix}-${key}`);
        if (!el) return;
        el.classList.toggle("met", met);
        el.classList.toggle("unmet-error", !met && highlightUnmet);
      });
      return Object.values(checks).every(Boolean);
    };

    const updateConfirmHint = () => {
      const pwd = passwordInput.value;
      const confirm = confirmInput.value;
      if (!confirm) {
        confirmHint.textContent = "";
        confirmHint.className = "field-hint";
        return true;
      }
      if (pwd === confirm) {
        confirmHint.textContent = "Passwords match";
        confirmHint.className = "field-hint success";
        return true;
      }
      confirmHint.textContent = "Passwords do not match";
      confirmHint.className = "field-hint error";
      return false;
    };

    passwordInput.addEventListener("input", () => {
      updatePasswordChecklist(false);
      if (confirmInput.value) updateConfirmHint();
    });
    confirmInput.addEventListener("input", updateConfirmHint);

    return { updatePasswordChecklist, updateConfirmHint, passwordInput, confirmInput };
  },

  getBrandLogoSvg() {
    return `<img src="/assets/logo.png" alt="ATITHYA Logo" class="brand-logo-img" />`;
  },

  renderAuthHeader(title, subtitle) {
    return `
      <div class="auth-brand">
        <div class="auth-logo" aria-hidden="true">
          ${this.getBrandLogoSvg()}
        </div>
        <h2 class="auth-title">${title}</h2>
        <p class="auth-subtitle">${subtitle}</p>
      </div>
    `;
  },

  renderAuthTabs(activeTab) {
    return `
      <div class="auth-tabs" role="tablist">
        <button type="button" class="auth-tab ${activeTab === "login" ? "active" : ""}" id="tab-login">Login</button>
        <button type="button" class="auth-tab ${activeTab === "register" ? "active" : ""}" id="tab-register">Create Account</button>
      </div>
    `;
  },

  bindPasswordToggle(btnId, inputId) {
    const btn = document.getElementById(btnId);
    const input = document.getElementById(inputId);
    if (!btn || !input) return;
    btn.addEventListener("click", () => {
      const isPassword = input.type === "password";
      input.type = isPassword ? "text" : "password";
      btn.textContent = isPassword ? "Hide" : "Show";
      btn.setAttribute("aria-label", isPassword ? "Hide password" : "Show password");
    });
  },

  renderLogin(noticeMessage = "", prefillIdentifier = "") {
    if (window.location.hash === "#register" || window.location.hash === "#forgot-password") {
      history.replaceState(null, "", "#login");
    }
    const root = document.getElementById("root");
    root.innerHTML = `
      <div class="auth-screen">
        <div class="auth-card">
          ${this.renderAuthHeader("Welcome Back", "Login to manage hotel rooms, dining, and billing.")}
          ${this.renderAuthTabs("login")}
          ${noticeMessage ? `<div id="login-notice" class="auth-success" style="display:block;">${this.escapeHtml(noticeMessage)}</div>` : ""}
          <form id="login-form">
            <div class="form-group">
              <label class="form-label" for="login-username">Email Address</label>
              <input type="text" id="login-username" class="form-control" placeholder="Enter your Email" value="${this.escapeHtml(prefillIdentifier)}" required autocomplete="email" />
            </div>
            <div class="form-group">
              <div class="auth-label-row">
                <label class="form-label" for="login-password">Password</label>
                <button type="button" class="auth-link-btn" id="go-to-forgot-password">Forgot password?</button>
              </div>
              <div class="password-input-wrap">
                <input type="password" id="login-password" class="form-control" placeholder="Enter your Password" required autocomplete="current-password" />
                <button type="button" id="toggle-login-password" class="password-toggle-btn" aria-label="Show password">Show</button>
              </div>
            </div>
            <div id="login-error" class="auth-error"></div>
            <button type="submit" id="login-submit-btn" class="btn btn-primary auth-submit-btn">Login to Account</button>
            <div class="auth-footer-switch">
              New staff member? <button type="button" class="auth-link-btn" id="go-to-register">Create an account</button>
            </div>
          </form>
        </div>
      </div>
    `;

    this.bindPasswordToggle("toggle-login-password", "login-password");
    document.getElementById("tab-register").addEventListener("click", () => this.renderRegister());
    document.getElementById("go-to-register").addEventListener("click", () => this.renderRegister());
    document.getElementById("go-to-forgot-password").addEventListener("click", () => {
      const typed = document.getElementById("login-username").value.trim();
      this.renderForgotPassword(typed);
    });

    document.getElementById("login-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const u = document.getElementById("login-username").value.trim();
      const p = document.getElementById("login-password").value;
      const errEl = document.getElementById("login-error");
      const submitBtn = document.getElementById("login-submit-btn");
      errEl.style.display = "none";
      submitBtn.disabled = true;
      submitBtn.textContent = "Logging In...";

      try {
        const res = await ApiClient.login(u, p);
        if (res && res.vendor_otp_required) {
          this.renderVendorOtpStep(u, res);
          return;
        }
        ApiClient.setSession(res);
        window.location.hash = "";
        window.location.reload();
      } catch (err) {
        errEl.innerText = err.message || "Invalid credentials";
        errEl.style.display = "block";
        submitBtn.disabled = false;
        submitBtn.textContent = "Login to Account";
      }
    });
  },

  renderForgotPassword(prefillIdentifier = "") {
    if (window.location.hash !== "#forgot-password") {
      history.replaceState(null, "", "#forgot-password");
    }
    const root = document.getElementById("root");
    root.innerHTML = `
      <div class="auth-screen">
        <div class="auth-card">
          ${this.renderAuthHeader("Reset Password", "Enter your email or username to receive a 6-digit verification code.")}
          <form id="forgot-request-form" novalidate>
            <div class="form-group">
              <label class="form-label" for="forgot-identifier">Email Address or Username</label>
              <input type="text" id="forgot-identifier" class="form-control" placeholder="Enter your Email or Username" value="${this.escapeHtml(prefillIdentifier)}" required autocomplete="email" />
            </div>
            <div id="forgot-request-error" class="auth-error"></div>
            <button type="submit" id="forgot-request-btn" class="btn btn-primary auth-submit-btn">Send Reset Code</button>
          </form>

          <form id="forgot-verify-form" style="display:none;" novalidate>
            <div id="forgot-delivery-info" class="auth-info"></div>
            <div class="form-group">
              <label class="form-label" for="reset-code">Verification Code (OTP)</label>
              <input type="text" id="reset-code" class="form-control" placeholder="Enter 6-digit code" maxlength="6" inputmode="numeric" required autocomplete="one-time-code" />
            </div>
            <div id="forgot-verify-error" class="auth-error"></div>
            <button type="submit" id="forgot-verify-btn" class="btn btn-primary auth-submit-btn">Verify OTP</button>
            <div class="auth-footer-switch" style="margin-top:12px;">
              Need another code? <button type="button" class="auth-link-btn" id="resend-reset-code">Request a new code</button>
            </div>
          </form>

          <form id="forgot-reset-form" style="display:none;" novalidate>
            <div id="forgot-verified-info" class="auth-success" style="display:block;">OTP verified. Please set your new password.</div>
            <div class="form-group">
              <label class="form-label" for="reset-new-password">New Password</label>
              <div class="password-input-wrap">
                <input type="password" id="reset-new-password" class="form-control" placeholder="Create a strong password" required autocomplete="new-password" />
                <button type="button" id="toggle-reset-password" class="password-toggle-btn" aria-label="Show password">Show</button>
              </div>
              ${this.renderPasswordRulesHtml("reset-rule")}
            </div>
            <div class="form-group">
              <label class="form-label" for="reset-confirm-password">Confirm New Password</label>
              <div class="password-input-wrap">
                <input type="password" id="reset-confirm-password" class="form-control" placeholder="Re-enter your new password" required autocomplete="new-password" />
                <button type="button" id="toggle-reset-confirm" class="password-toggle-btn" aria-label="Show password">Show</button>
              </div>
              <div id="reset-confirm-hint" class="field-hint"></div>
            </div>
            <div id="forgot-reset-error" class="auth-error"></div>
            <button type="submit" id="forgot-reset-btn" class="btn btn-primary auth-submit-btn">Reset Password</button>
          </form>

          <div class="auth-footer-switch">
            Remember your password? <button type="button" class="auth-link-btn" id="back-to-login">Back to Login</button>
          </div>
        </div>
      </div>
    `;

    let activeIdentifier = prefillIdentifier.trim();
    let verifiedCode = "";
    const subtitleEl = document.querySelector(".auth-subtitle");
    const requestForm = document.getElementById("forgot-request-form");
    const verifyForm = document.getElementById("forgot-verify-form");
    const resetForm = document.getElementById("forgot-reset-form");
    const deliveryInfo = document.getElementById("forgot-delivery-info");

    this.bindPasswordToggle("toggle-reset-password", "reset-new-password");
    this.bindPasswordToggle("toggle-reset-confirm", "reset-confirm-password");
    const checklist = this.bindPasswordChecklist(
      "reset-new-password",
      "reset-confirm-password",
      "reset-confirm-hint",
      "reset-rule"
    );

    document.getElementById("back-to-login").addEventListener("click", () => {
      this.renderLogin("", activeIdentifier);
    });

    document.getElementById("resend-reset-code").addEventListener("click", () => {
      verifyForm.style.display = "none";
      resetForm.style.display = "none";
      requestForm.style.display = "block";
      verifiedCode = "";
      if (subtitleEl) subtitleEl.textContent = "Enter your email or username to receive a 6-digit verification code.";
      document.getElementById("forgot-request-error").style.display = "none";
      document.getElementById("forgot-verify-error").style.display = "none";
      document.getElementById("forgot-identifier").value = activeIdentifier;
    });

    requestForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const identifier = document.getElementById("forgot-identifier").value.trim();
      const errEl = document.getElementById("forgot-request-error");
      const btn = document.getElementById("forgot-request-btn");
      errEl.style.display = "none";

      if (!identifier) {
        errEl.innerText = "Please enter your email address or username.";
        errEl.style.display = "block";
        return;
      }

      btn.disabled = true;
      btn.textContent = "Sending Code...";
      try {
        const res = await ApiClient.forgotPassword(identifier);
        activeIdentifier = identifier;
        verifiedCode = "";
        requestForm.style.display = "none";
        resetForm.style.display = "none";
        verifyForm.style.display = "block";
        if (subtitleEl) subtitleEl.textContent = "Enter the 6-digit verification code sent to your email.";

        if (res.delivery_mode === "local" && res.reset_code) {
          deliveryInfo.innerHTML = `
            <div>${this.escapeHtml(res.message)}</div>
            <div class="auth-reset-code-badge">${this.escapeHtml(res.reset_code)}</div>
          `;
        } else {
          deliveryInfo.textContent = res.message;
        }
        deliveryInfo.style.display = "block";
        document.getElementById("reset-code").value = "";
        document.getElementById("forgot-verify-error").style.display = "none";
        document.getElementById("reset-code").focus();
      } catch (err) {
        errEl.innerText = err.message || "Could not process password reset request.";
        errEl.style.display = "block";
      } finally {
        btn.disabled = false;
        btn.textContent = "Send Reset Code";
      }
    });

    verifyForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const code = document.getElementById("reset-code").value.trim();
      const errEl = document.getElementById("forgot-verify-error");
      const btn = document.getElementById("forgot-verify-btn");
      errEl.style.display = "none";

      if (!/^\d{6}$/.test(code)) {
        errEl.innerText = "Please enter the 6-digit verification code.";
        errEl.style.display = "block";
        return;
      }

      btn.disabled = true;
      btn.textContent = "Verifying OTP...";
      try {
        await ApiClient.verifyResetOtp(activeIdentifier, code);
        verifiedCode = code;
        verifyForm.style.display = "none";
        resetForm.style.display = "block";
        if (subtitleEl) subtitleEl.textContent = "Create a strong new password for your account.";
        document.getElementById("forgot-reset-error").style.display = "none";
        checklist.passwordInput.focus();
      } catch (err) {
        errEl.innerText = err.message || "Invalid or expired verification code.";
        errEl.style.display = "block";
      } finally {
        btn.disabled = false;
        btn.textContent = "Verify OTP";
      }
    });

    resetForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = document.getElementById("forgot-reset-error");
      const btn = document.getElementById("forgot-reset-btn");
      const newPassword = checklist.passwordInput.value;
      const confirmPassword = checklist.confirmInput.value;
      errEl.style.display = "none";

      if (!checklist.updatePasswordChecklist(true)) {
        errEl.innerText = "Password must meet all 4 requirements: 8+ chars, Uppercase, Lowercase, and Number.";
        errEl.style.display = "block";
        checklist.passwordInput.focus();
        return;
      }
      if (newPassword !== confirmPassword) {
        checklist.updateConfirmHint();
        errEl.innerText = "Passwords do not match.";
        errEl.style.display = "block";
        checklist.confirmInput.focus();
        return;
      }

      btn.disabled = true;
      btn.textContent = "Resetting Password...";
      try {
        const res = await ApiClient.resetPassword({
          email_or_username: activeIdentifier,
          code: verifiedCode,
          new_password: newPassword
        });
        this.renderLogin(res.message || "Password reset successfully. Please log in.", activeIdentifier);
      } catch (err) {
        errEl.innerText = err.message || "Failed to reset password.";
        errEl.style.display = "block";
        btn.disabled = false;
        btn.textContent = "Reset Password";
      }
    });
  },

  renderRegister() {
    if (window.location.hash !== "#register") {
      history.replaceState(null, "", "#register");
    }
    const root = document.getElementById("root");
    root.innerHTML = `
      <div class="auth-screen">
        <div class="auth-card auth-card-register">
          ${this.renderAuthHeader("Create an Account", "Join our hospitality platform to manage rooms, orders, and billing.")}
          ${this.renderAuthTabs("register")}
          <form id="register-form" novalidate>
            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="reg-fullname">Full Name</label>
                <input type="text" id="reg-fullname" class="form-control" placeholder="e.g. Priya Sharma" required autocomplete="name" />
              </div>
              <div class="form-group">
                <label class="form-label" for="reg-username">Username</label>
                <input type="text" id="reg-username" class="form-control" placeholder="e.g. priya_sharma" required autocomplete="username" />
              </div>
            </div>

            <div class="form-group">
              <label class="form-label" for="reg-email">Email Address</label>
              <input type="email" id="reg-email" class="form-control" placeholder="priya@gmail.com" required autocomplete="email" />
            </div>

            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="reg-phone">Phone Number <span style="font-weight:400; color:var(--text-muted);">(Optional)</span></label>
                <input type="tel" id="reg-phone" class="form-control" placeholder="9876543210" autocomplete="tel" />
              </div>
              <div class="form-group">
                <label class="form-label" for="reg-role">Staff Role</label>
                <select id="reg-role" class="form-control" required>
                  <option value="cashier" selected>Cashier</option>
                  <option value="waiter">Waiter</option>
                  <option value="chef">Chef</option>
                </select>
              </div>
            </div>

            <div class="form-group">
              <label class="form-label" for="reg-password">Password</label>
              <div class="password-input-wrap">
                <input type="password" id="reg-password" class="form-control" placeholder="Create a strong password" required autocomplete="new-password" />
                <button type="button" id="toggle-reg-password" class="password-toggle-btn" aria-label="Show password">Show</button>
              </div>
              ${this.renderPasswordRulesHtml("rule")}
            </div>

            <div class="form-group">
              <label class="form-label" for="reg-confirm-password">Confirm Password</label>
              <div class="password-input-wrap">
                <input type="password" id="reg-confirm-password" class="form-control" placeholder="Re-enter your password" required autocomplete="new-password" />
                <button type="button" id="toggle-reg-confirm" class="password-toggle-btn" aria-label="Show password">Show</button>
              </div>
              <div id="confirm-password-hint" class="field-hint"></div>
            </div>

            <div id="register-error" class="auth-error"></div>
            <button type="submit" id="register-submit-btn" class="btn btn-primary auth-submit-btn">Create Account</button>

            <div class="auth-footer-switch">
              Already have an account? <button type="button" class="auth-link-btn" id="go-to-login">Login</button>
            </div>
          </form>
        </div>
      </div>
    `;

    this.bindPasswordToggle("toggle-reg-password", "reg-password");
    this.bindPasswordToggle("toggle-reg-confirm", "reg-confirm-password");

    document.getElementById("tab-login").addEventListener("click", () => this.renderLogin());
    document.getElementById("go-to-login").addEventListener("click", () => this.renderLogin());

    const {
      updatePasswordChecklist,
      updateConfirmHint,
      passwordInput,
      confirmInput
    } = this.bindPasswordChecklist("reg-password", "reg-confirm-password", "confirm-password-hint", "rule");

    document.getElementById("register-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const errEl = document.getElementById("register-error");
      const submitBtn = document.getElementById("register-submit-btn");
      errEl.style.display = "none";

      const fullName = document.getElementById("reg-fullname").value.trim();
      const username = document.getElementById("reg-username").value.trim();
      const email = document.getElementById("reg-email").value.trim();
      const phone = document.getElementById("reg-phone").value.trim();
      const roleName = document.getElementById("reg-role").value;
      const password = passwordInput.value;
      const confirmPassword = confirmInput.value;

      if (fullName.length < 2) {
        errEl.innerText = "Please enter your full name (at least 2 characters).";
        errEl.style.display = "block";
        return;
      }
      if (!/^[a-zA-Z0-9_.-]{3,50}$/.test(username)) {
        errEl.innerText = "Username must be 3-50 characters using letters, numbers, '.', '-', or '_'.";
        errEl.style.display = "block";
        return;
      }
      if (!/^[^@\s]+@[^@\s]+\.[^@\s]+$/.test(email)) {
        errEl.innerText = "Please enter a valid email address.";
        errEl.style.display = "block";
        return;
      }

      const allRulesMet = updatePasswordChecklist(true);
      if (!allRulesMet) {
        errEl.innerText = "Password must meet all 4 requirements: 8+ chars, Uppercase, Lowercase, and Number.";
        errEl.style.display = "block";
        passwordInput.focus();
        return;
      }

      if (password !== confirmPassword) {
        updateConfirmHint();
        errEl.innerText = "Passwords do not match.";
        errEl.style.display = "block";
        confirmInput.focus();
        return;
      }

      submitBtn.disabled = true;
      submitBtn.textContent = "Creating Account...";

      try {
        const res = await ApiClient.register({
          full_name: fullName,
          username,
          email,
          phone: phone || null,
          role_name: roleName,
          password
        });
        ApiClient.setSession(res);
        window.location.hash = "";
        window.location.reload();
      } catch (err) {
        errEl.innerText = err.message || "Registration failed. Please check your details.";
        errEl.style.display = "block";
        submitBtn.disabled = false;
        submitBtn.textContent = "Create Account";
      }
    });
  },

  getUserRole() {
    return String(this.currentUser?.role || "").toLowerCase();
  },

  isAdmin() {
    return this.getUserRole() === "admin";
  },

  isCashier() {
    return this.getUserRole() === "cashier";
  },

  getDefaultModule() {
    if (this.isCashier()) return "billing";
    return "dashboard";
  },

  getNavItems() {
    const roomBillsIcon = `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="2" y="5" width="20" height="14" rx="2"/><line x1="2" y1="10" x2="22" y2="10"/></svg>`;
    const cashierNavItems = [
      {
        id: "billing",
        label: "Billing &amp; Invoices",
        title: "Folio Engine, Combined Billing & Invoices",
        icon: roomBillsIcon
      },
      {
        id: "inventory",
        label: "Inventory &amp; Stock",
        title: "Raw Materials, Ingredients & Stock Tracking",
        icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 8a2 2 0 0 0-1-1.73l-7-4a2 2 0 0 0-2 0l-7 4A2 2 0 0 0 3 8v8a2 2 0 0 0 1 1.73l7 4a2 2 0 0 0 2 0l7-4A2 2 0 0 0 21 16Z"/><path d="m3.3 7 8.7 5 8.7-5"/><path d="M12 22V12"/></svg>`
      },
      {
        id: "reports",
        label: "Reports &amp; GST",
        title: "Financial Reports & GST Tax Filings",
        icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M3 3v18h18"/><path d="m19 9-5 5-4-4-3 3"/></svg>`
      }
    ];

    if (this.isCashier()) {
      return cashierNavItems;
    }

    return [
      {
        id: "dashboard",
        label: "Dashboard",
        title: "Executive & Operational Dashboard",
        icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="3" width="7" height="9" rx="1"/><rect x="14" y="3" width="7" height="5" rx="1"/><rect x="14" y="12" width="7" height="9" rx="1"/><rect x="3" y="16" width="7" height="5" rx="1"/></svg>`
      },
      {
        id: "orders",
        label: "Order Management",
        title: "Live Restaurant & Room Service Orders",
        icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M9 5H7a2 2 0 0 0-2 2v12a2 2 0 0 0 2 2h10a2 2 0 0 0 2-2V7a2 2 0 0 0-2-2h-2"/><rect x="9" y="3" width="6" height="4" rx="1"/><path d="M9 12h6"/><path d="M9 16h4"/></svg>`
      },
      {
        id: "tables",
        label: "Floor &amp; Tables",
        title: "Restaurant Floor Plan & Table Occupancy",
        icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><rect x="3" y="4" width="18" height="16" rx="2"/><path d="M3 10h18"/><path d="M10 4v16"/></svg>`
      },
      {
        id: "menu",
        label: "Food Menu",
        title: "Menu Catalog & Item Pricing",
        icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M4 19.5v-15A2.5 2.5 0 0 1 6.5 2H20v20H6.5a2.5 2.5 0 0 1 0-5H20"/><path d="M8 7h8"/><path d="M8 11h6"/></svg>`
      },
      ...cashierNavItems,
      ...(this.isAdmin() ? [
        {
          id: "users-customers",
          label: "Users &amp; Customers",
          title: "Staff Users & Guest Customers Directory",
          icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M16 21v-2a4 4 0 0 0-4-4H6a4 4 0 0 0-4 4v2"/><circle cx="9" cy="7" r="4"/><path d="M22 21v-2a4 4 0 0 0-3-3.87"/><path d="M16 3.13a4 4 0 0 1 0 7.75"/></svg>`
        },
        {
          id: "database-config",
          label: "Database Config",
          title: "PostgreSQL Database Configuration",
          icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><ellipse cx="12" cy="5" rx="9" ry="3"/><path d="M3 5v14c0 1.66 4 3 9 3s9-1.34 9-3V5"/><path d="M3 12c0 1.66 4 3 9 3s9-1.34 9-3"/></svg>`
        },
        {
          id: "data-backups",
          label: "Data Backups",
          title: "Automated Daily Data Backups",
          icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><path d="M21 15v4a2 2 0 0 1-2 2H5a2 2 0 0 1-2-2v-4"/><polyline points="7 10 12 15 17 10"/><line x1="12" y1="15" x2="12" y2="3"/></svg>`
        },
        {
          id: "admin-credentials",
          label: "Admin Account",
          title: "Admin Username & Password",
          icon: `<svg class="nav-icon" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true"><circle cx="7.5" cy="15.5" r="5.5"/><path d="m21 2-9.6 9.6"/><path d="m15.5 7.5 3 3L22 7l-3-3"/></svg>`
        }
      ] : [])
    ];
  },

  isModuleAllowed(module) {
    return this.getNavItems().some((item) => item.id === module);
  },

  renderAppShell() {
    const root = document.getElementById("root");
    const fullName = this.currentUser.full_name || "User";
    const safeName = this.escapeHtml(fullName);
    const safeRole = this.escapeHtml(this.currentUser.role || "staff");
    const initials = this.escapeHtml(this.getUserInitials(fullName));
    const navItems = this.getNavItems();
    const initialModule = this.isModuleAllowed(this.activeModule) ? this.activeModule : this.getDefaultModule();
    const initialTitle = navItems.find((item) => item.id === initialModule)?.title || "ATITHYA";
    root.innerHTML = `
      <div id="app-container">
        <!-- Sidebar -->
        <aside class="sidebar">
          <div class="brand-section">
            <div class="brand-icon" aria-hidden="true">${this.getBrandLogoSvg()}</div>
            <div>
              <div class="brand-title">ATITHYA</div>
              <div class="brand-subtitle">${this.isCashier() ? "Billing & Accounts" : "Restaurant Management"}</div>
            </div>
          </div>
          <nav class="nav-menu">
            ${this.isCashier() ? `<div class="nav-divider">Cashier Desk</div>` : ""}
            ${navItems.map((item) => `
              <div class="nav-item ${item.id === initialModule ? "active" : ""}" onclick="App.navigate('${item.id}')" id="nav-${item.id}">
                ${item.icon}
                <span>${item.label}</span>
                ${item.id === "billing" ? `<span class="nav-badge" id="billing-requests-badge" style="display:none;">0</span>` : ""}
              </div>
            `).join("")}
          </nav>
          <div class="user-profile-section">
            <div class="user-avatar" aria-hidden="true">${initials}</div>
            <div class="user-details">
              <div class="user-name" title="${safeName}">${safeName}</div>
              <span class="user-role-badge">${safeRole}</span>
            </div>
            <button class="logout-btn" onclick="ApiClient.logout()" title="Logout" aria-label="Logout">
              <svg width="18" height="18" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                <path d="M9 21H5a2 2 0 0 1-2-2V5a2 2 0 0 1 2-2h4"/>
                <polyline points="16 17 21 12 16 7"/>
                <line x1="21" y1="12" x2="9" y2="12"/>
              </svg>
            </button>
          </div>
        </aside>

        <!-- Main Viewport -->
        <main class="main-viewport">
          <header class="top-header">
            <div class="header-title" id="page-title">${this.escapeHtml(initialTitle)}</div>
            <div class="header-actions">
              <div class="system-status-indicator" id="system-status-badge">
                <span class="pulse-dot"></span> Local Server Live
              </div>
              <button class="btn btn-outline" onclick="App.refreshCurrentView()">
                <svg width="15" height="15" viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">
                  <path d="M21 12a9 9 0 0 0-9-9 9.75 9.75 0 0 0-6.74 2.74L3 8"/>
                  <path d="M3 3v5h5"/>
                  <path d="M3 12a9 9 0 0 0 9 9 9.75 9.75 0 0 0 6.74-2.74L21 16"/>
                  <path d="M16 16h5v5"/>
                </svg>
                <span>Refresh</span>
              </button>
            </div>
          </header>
          <div id="license-alert-banner"></div>
          <div id="cashier-alert-banner"></div>
          <section class="view-content" id="view-content">
            <!-- Dynamic module content injected here -->
          </section>
        </main>
      </div>

      <!-- Shared Modal Dialog Container -->
      <div class="modal-overlay" id="main-modal">
        <div class="modal-content" id="modal-container"></div>
      </div>
      <!-- Toast Container -->
      <div id="toast-container" style="position:fixed; top:76px; right:24px; z-index:9999; display:flex; flex-direction:column; gap:8px; pointer-events:none; max-width:min(420px, calc(100vw - 48px));"></div>
    `;
  },

  navigate(module) {
    if (!this.isModuleAllowed(module)) {
      module = this.getDefaultModule();
    }
    this.activeModule = module;
    document.querySelectorAll(".nav-item").forEach((el) => el.classList.remove("active"));
    const activeNav = document.getElementById(`nav-${module}`);
    if (activeNav) activeNav.classList.add("active");

    const pageTitle = document.getElementById("page-title");
    const matchedNav = this.getNavItems().find((item) => item.id === module);
    if (pageTitle) pageTitle.innerText = matchedNav?.title || "ATITHYA";
    if (module === "billing") {
      const bannerHost = document.getElementById("cashier-alert-banner");
      if (bannerHost) bannerHost.innerHTML = "";
    }

    switch (module) {
      case "dashboard": this.renderDashboardView(); break;
      case "orders": this.renderOrdersView(); break;
      case "tables": this.renderTablesView(); break;
      case "menu": this.renderMenuView(); break;
      case "billing": this.renderBillingView(); break;
      case "inventory": this.renderInventoryView(); break;
      case "reports": this.renderReportsView(); break;
      case "users-customers": this.renderUsersCustomersView(); break;
      case "database-config": this.renderDatabaseConfigView(); break;
      case "data-backups": this.renderDataBackupsView(); break;
      case "admin-credentials": this.renderAdminCredentialsView(); break;
    }
  },

  refreshCurrentView() {
    this.navigate(this.activeModule);
    this.showToast("View refreshed with authoritative database state", "info");
  },

  // 1. DASHBOARD MODULE
  async renderDashboardView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading live database telemetry...</div>`;

    try {
      const metrics = await ApiClient.getDashboardMetrics();
      const charts = await ApiClient.getDashboardCharts();
      const dailyPoints = charts.daily_revenue_7_days || [];
      const maxDailyRevenue = Math.max(...dailyPoints.map((pt) => Number(pt.value || 0)), 1);
      const paymentPoints = (charts.payment_methods_breakdown || []).filter(
        (pt) => String(pt.label || "").trim().toLowerCase().replace(/_/g, " ") !== "bank transfer"
      );
      const totalPaymentValue = paymentPoints.reduce((sum, pt) => sum + Number(pt.value || 0), 0);

      container.innerHTML = `
        <div class="metrics-grid">
          <div class="metric-card">
            <span class="metric-title">Total Revenue Today</span>
            <div class="metric-value">${this.formatPaise(metrics.total_revenue_today_paise)}</div>
            <div class="metric-footer">Restaurant: ${this.formatPaise(metrics.restaurant_revenue_paise)} | Hotel: ${this.formatPaise(metrics.hotel_revenue_paise)}</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Room Occupancy</span>
            <div class="metric-value">${metrics.occupancy_rate_percent}%</div>
            <div class="metric-footer">${metrics.occupied_rooms} Occupied · ${metrics.available_rooms} Available · ${metrics.reserved_rooms} Reserved</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Active Food Orders</span>
            <div class="metric-value">${metrics.total_food_orders}</div>
            <div class="metric-footer">${metrics.completed_orders} Completed · ${metrics.pending_orders} In Kitchen/Serving</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Today's Expenses</span>
            <div class="metric-value" style="color:var(--danger);">${this.formatPaise(metrics.today_expenses_paise)}</div>
            <div class="metric-footer">Est. Net Profit: <b style="color:var(--success); margin-left:4px;">${this.formatPaise(metrics.estimated_net_profit_paise)}</b></div>
          </div>
        </div>

        <!-- 7-Day Revenue Trend & Category Breakdown -->
        <div class="dashboard-charts-grid">
          <div class="card">
            <div class="card-header">
              <span class="card-title">Recent 7-Day Revenue Trend (₹)</span>
            </div>
            <div class="revenue-chart">
              ${dailyPoints.map((pt) => {
                const val = Number(pt.value || 0);
                const isZero = val <= 0;
                const barHeight = isZero ? 4 : Math.max(12, Math.round((val / maxDailyRevenue) * 132));
                const formattedShort = isZero ? "₹0" : `₹${val.toLocaleString("en-IN", { maximumFractionDigits: 2 })}`;
                const safeLabel = this.escapeHtml(pt.label);
                return `
                  <div class="revenue-bar-col" title="${safeLabel}: ${this.formatRupees(val)}">
                    <span class="revenue-bar-value ${isZero ? "" : "has-value"}">${formattedShort}</span>
                    <div class="revenue-bar-track">
                      <div class="revenue-bar-fill ${isZero ? "is-zero" : ""}" style="${isZero ? "" : `height:${barHeight}px;`}"></div>
                    </div>
                    <span class="revenue-bar-label">${safeLabel}</span>
                  </div>
                `;
              }).join("")}
            </div>
          </div>

          <div class="card">
            <div class="card-header">
              <span class="card-title">Payment Channels</span>
            </div>
            <div class="payment-channels-list">
              ${paymentPoints.length === 0
                ? `<div style="color:var(--text-muted); font-size:13px; text-align:center;">No payment records yet.</div>`
                : paymentPoints.map((pt) => {
                    const val = Number(pt.value || 0);
                    const pct = totalPaymentValue > 0 ? Math.round((val / totalPaymentValue) * 100) : 0;
                    const barWidth = (val > 0 && totalPaymentValue > 0) ? Math.max(4, (val / totalPaymentValue) * 100) : 0;
                    return `
                      <div class="payment-channel-row">
                        <div class="payment-channel-header">
                          <span class="payment-channel-name">
                            <span>${this.escapeHtml(this.formatPaymentChannelLabel(pt.label))}</span>
                            <span class="payment-channel-pct">${pct}%</span>
                          </span>
                          <span class="payment-channel-amount">${this.formatRupees(val)}</span>
                        </div>
                        <div class="payment-channel-track">
                          <div class="payment-channel-fill" style="width:${barWidth.toFixed(1)}%;"></div>
                        </div>
                      </div>
                    `;
                  }).join("")}
            </div>
          </div>
        </div>
      `;
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger); padding:20px;">Failed to load metrics: ${err.message}</div>`;
    }
  },

  // 2. ORDER MANAGEMENT MODULE
  async renderOrdersView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Fetching orders...</div>`;

    try {
      const orders = await ApiClient.getOrders();
      container.innerHTML = `
        <div class="card">
          <div class="card-header">
            <span class="card-title">Live Orders (${orders.length})</span>
          </div>
          <div class="table-responsive">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Order #</th>
                  <th>Type</th>
                  <th>Destination</th>
                  <th>Waiter</th>
                  <th>Items Summary</th>
                  <th>Total</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                ${orders.length === 0 ? `
                  <tr>
                    <td colspan="8" style="text-align:center; color:var(--text-muted); padding:28px;">No orders found.</td>
                  </tr>
                ` : orders.map((ord) => `
                  <tr>
                    <td><b>${this.escapeHtml(ord.order_number)}</b></td>
                    <td><span class="badge badge-neutral">${this.escapeHtml(ord.order_type.replace('_', ' '))}</span></td>
                    <td><b>${ord.table_number ? 'Table ' + this.escapeHtml(ord.table_number) : (ord.room_number ? 'Room ' + this.escapeHtml(ord.room_number) : 'Takeaway')}</b></td>
                    <td>${this.escapeHtml(ord.waiter_name)}</td>
                    <td>${ord.items.map(i => `${this.escapeHtml(i.item_name)} (x${i.quantity})${i.item_status === 'ready' && ord.status !== 'served' && ord.status !== 'completed' ? ' <span class="badge badge-success">Dish is ready</span>' : ''}`).join(", ")}</td>
                    <td><b>${this.formatPaise(ord.total_paise)}</b></td>
                    <td>
                      <span class="badge ${ord.status === 'ready' ? 'badge-success' : (ord.status === 'preparing' ? 'badge-warning' : 'badge-info')}">
                        ${ord.status === 'ready' ? 'Dish is ready' : this.escapeHtml(ord.status)}
                      </span>
                      ${ord.bill_requested && ord.status !== 'completed' && ord.status !== 'cancelled' ? `
                        <span class="badge badge-warning" style="margin-left:4px;">Bill Transferred</span>
                      ` : ''}
                    </td>
                    <td>
                      <div style="display:flex; gap:6px; flex-wrap:wrap;">
                        ${ord.status !== 'completed' && ord.status !== 'cancelled' && !ord.bill_requested && ord.order_type !== 'room_service' ? `
                          <button type="button" class="btn btn-accent btn-sm" onclick="App.requestOrderBill('${this.escapeHtml(ord.id)}')">Send to Cashier</button>
                        ` : ''}
                        ${ord.status !== 'completed' && ord.status !== 'cancelled' ? `
                          <button type="button" class="btn btn-outline btn-sm" onclick="App.updateOrderStatus('${this.escapeHtml(ord.id)}', 'completed')">Complete</button>
                        ` : ''}
                      </div>
                    </td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async updateOrderStatus(orderId, status) {
    try {
      await ApiClient.updateOrderStatus(orderId, status);
      this.showToast(`Order status updated to ${status}`, "success");
      this.refreshBillRequestsBadge();
      this.navigate(this.activeModule);
    } catch (err) {
      this.showToast(`Failed to update order: ${err.message}`, "danger");
    }
  },

  async requestOrderBill(orderId) {
    try {
      const res = await ApiClient.requestBill(orderId);
      this.showToast(res.message || "Bill transferred to Cashier.", "success");
      this.refreshBillRequestsBadge();
      this.navigate(this.activeModule);
    } catch (err) {
      this.showToast(`Failed to transfer bill: ${err.message}`, "danger");
    }
  },

  // 3. TABLE MANAGEMENT MODULE
  formatTableElapsedTime(occupiedSince) {
    if (!occupiedSince) return "1 min";
    const startMs = new Date(occupiedSince).getTime();
    if (Number.isNaN(startMs)) return "1 min";
    const elapsedMins = Math.max(1, Math.floor((Date.now() - startMs) / 60000) + 1);
    return `${elapsedMins} min`;
  },

  refreshTableElapsedTimers() {
    document.querySelectorAll(".table-elapsed-badge[data-occupied-start-ms]").forEach((el) => {
      const startMs = Number(el.getAttribute("data-occupied-start-ms"));
      if (!Number.isNaN(startMs) && startMs > 0) {
        el.textContent = `⏱ ${this.formatTableElapsedTime(startMs)}`;
      }
    });
  },

  async renderTablesView() {
    if (this._tableTimerInterval) {
      clearInterval(this._tableTimerInterval);
      this._tableTimerInterval = null;
    }
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading floor plan...</div>`;

    try {
      const tables = await ApiClient.getTables();
      const isAdmin = this.isAdmin();
      container.innerHTML = `
        <div class="card">
          <div class="card-header">
            <span class="card-title">Restaurant Floor Map (${tables.length} Tables)</span>
            <div style="display:flex; align-items:center; gap:16px; flex-wrap:wrap;">
              <div style="display:flex; gap:12px; font-size:12px;">
                <span style="color:#22C55E;">● Available</span>
                <span style="color:#EF4444;">● Occupied</span>
                <span style="color:#F59E0B;">● Waiting for Bill</span>
              </div>
              ${isAdmin ? `<button type="button" class="btn btn-primary btn-sm" onclick="App.showAddTableModal()">+ Add Table</button>` : ""}
            </div>
          </div>
          <div style="padding:20px;">
            <div class="floor-grid">
              ${tables.map((t) => {
                const isBusy = t.status === "occupied" || t.status === "waiting_bill";
                const startMs = isBusy
                  ? (typeof t.occupied_seconds === "number"
                      ? Date.now() - Math.max(0, t.occupied_seconds) * 1000
                      : (t.occupied_since ? new Date(t.occupied_since).getTime() : null))
                  : null;
                const elapsedLabel = startMs ? this.formatTableElapsedTime(startMs) : "";
                return `
                <div class="grid-card ${t.status}" onclick="App.onTableClick('${t.id}', '${t.status}', '${t.active_order_id || ''}')">
                  <div style="display:flex; justify-content:space-between; align-items:center; gap:8px;">
                    <b style="font-size:16px; white-space:nowrap;">${this.escapeHtml(t.table_number)}</b>
                    <span class="badge badge-neutral">${this.escapeHtml(t.category)}</span>
                  </div>
                  <div style="display:flex; justify-content:space-between; align-items:center; gap:6px; font-size:12px; color:var(--text-muted);">
                    <span>Capacity: ${t.seating_capacity} Guests</span>
                    ${elapsedLabel ? `<span class="badge badge-warning table-elapsed-badge" data-occupied-start-ms="${startMs}" style="text-transform:none; white-space:nowrap; font-variant-numeric:tabular-nums;">⏱ ${elapsedLabel}</span>` : ""}
                  </div>
                  <div style="margin-top:auto; display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:12px; font-weight:600;">
                    <span>
                      ${t.status === 'occupied' ? `<span style="color:var(--danger);">Occupied: ${this.formatPaise(t.running_total_paise)}</span>` : 
                        (t.status === 'waiting_bill' ? `<span style="color:var(--warning);">Waiting Bill: ${this.formatPaise(t.running_total_paise)}</span>` : 
                        `<span style="color:var(--success);">Available</span>`)}
                    </span>
                    ${isAdmin ? `
                      <div style="display:flex; align-items:center; gap:6px;">
                        <button type="button" class="btn btn-outline btn-sm" style="padding:3px 8px; font-size:11px;" onclick="event.stopPropagation(); App.showEditTableCapacityModal('${this.escapeHtml(t.id)}', '${this.escapeHtml(t.table_number)}', ${Number(t.seating_capacity || 4)})">Edit</button>
                        ${t.status === 'available' ? `
                          <button type="button" class="btn btn-danger-outline btn-sm" style="padding:3px 8px; font-size:11px;" onclick="event.stopPropagation(); App.confirmRemoveTable('${this.escapeHtml(t.id)}', '${this.escapeHtml(t.table_number)}')">Remove</button>
                        ` : ""}
                      </div>
                    ` : ""}
                  </div>
                </div>
              `;
              }).join("")}
            </div>
          </div>
        </div>
      `;
      if (tables.some((t) => (t.status === "occupied" || t.status === "waiting_bill") && t.occupied_since)) {
        this._tableTimerInterval = setInterval(() => {
          if (this.activeModule !== "tables") {
            clearInterval(this._tableTimerInterval);
            this._tableTimerInterval = null;
            return;
          }
          this.refreshTableElapsedTimers();
        }, 5000);
      }
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger);">Error: ${err.message}</div>`;
    }
  },

  async onTableClick(tableId, status, activeOrderId) {
    if (activeOrderId) {
      this.showFolioModal({ order_id: activeOrderId });
    } else {
      this.showToast("Table is currently available for walk-in guests or reservations.", "info");
    }
  },

  showConfirmRemoveModal({ title, message, confirmLabel = "Remove", onConfirm }) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";

    container.innerHTML = `
      <div class="modal-header">
        <b>${this.escapeHtml(title)}</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <div class="modal-body">
        <p style="margin:0; font-size:14px; color:var(--text-secondary); line-height:1.5;">${this.escapeHtml(message)}</p>
      </div>
      <div class="modal-footer">
        <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
        <button type="button" id="confirm-remove-btn" class="btn btn-danger-outline" style="font-weight:600;">${this.escapeHtml(confirmLabel)}</button>
      </div>
    `;

    const btn = document.getElementById("confirm-remove-btn");
    btn.addEventListener("click", async () => {
      btn.disabled = true;
      btn.textContent = "Removing...";
      try {
        await onConfirm();
      } finally {
        btn.disabled = false;
        btn.textContent = confirmLabel;
      }
    });
  },

  showEditTableCapacityModal(tableId, tableNumber, currentCapacity) {
    if (!this.isAdmin()) {
      this.showToast("Only admins can edit table capacity.", "warning");
      return;
    }

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";

    container.innerHTML = `
      <div class="modal-header">
        <b>Edit Table Capacity (${this.escapeHtml(tableNumber)})</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="edit-table-capacity-form">
        <div class="modal-body">
          <div class="form-group">
            <label class="form-label" for="edit-table-capacity">Seating Capacity (Guests) *</label>
            <input type="number" id="edit-table-capacity" class="form-control" required min="1" max="30" value="${Number(currentCapacity) || 4}" />
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">Save Capacity</button>
        </div>
      </form>
    `;

    document.getElementById("edit-table-capacity-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const seatingCapacity = parseInt(document.getElementById("edit-table-capacity").value, 10);
      if (!Number.isFinite(seatingCapacity) || seatingCapacity < 1 || seatingCapacity > 30) {
        this.showToast("Seating capacity must be between 1 and 30.", "warning");
        return;
      }

      try {
        await ApiClient.updateTableCapacity(tableId, seatingCapacity);
        this.closeModal();
        this.showToast(`Table '${tableNumber}' capacity updated to ${seatingCapacity} guests`, "success");
        this.renderTablesView();
      } catch (err) {
        this.showToast(err.message || "Failed to update table capacity", "danger");
      }
    });
  },

  confirmRemoveTable(tableId, tableNumber) {
    if (!this.isAdmin()) {
      this.showToast("Only admins can remove tables.", "warning");
      return;
    }
    this.showConfirmRemoveModal({
      title: `Remove Table ${tableNumber}`,
      message: `Are you sure you want to remove table "${tableNumber}" from the restaurant floor plan?`,
      confirmLabel: "Remove Table",
      onConfirm: async () => {
        try {
          await ApiClient.deleteTable(tableId);
          this.closeModal();
          this.showToast(`Table '${tableNumber}' removed`, "success");
          this.renderTablesView();
        } catch (err) {
          this.showToast(err.message || "Failed to remove table", "danger");
        }
      }
    });
  },

  confirmRemoveRoom(roomId, roomNumber) {
    if (!this.isAdmin()) {
      this.showToast("Only admins can remove rooms.", "warning");
      return;
    }
    this.showConfirmRemoveModal({
      title: `Remove Room ${roomNumber}`,
      message: `Are you sure you want to remove Room ${roomNumber} from the hotel directory?`,
      confirmLabel: "Remove Room",
      onConfirm: async () => {
        try {
          await ApiClient.deleteRoom(roomId);
          this.closeModal();
          this.showToast(`Room ${roomNumber} removed`, "success");
          this.renderRoomsView();
        } catch (err) {
          this.showToast(err.message || "Failed to remove room", "danger");
        }
      }
    });
  },

  showAddTableModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can add tables.", "warning");
      return;
    }

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";

    container.innerHTML = `
      <div class="modal-header">
        <b>Add New Restaurant Table</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="add-table-form">
        <div class="modal-body">
          <div class="form-group">
            <label class="form-label" for="new-table-number">Table Number *</label>
            <input type="text" id="new-table-number" class="form-control" required maxlength="20" placeholder="e.g. T-07, VIP-02" />
          </div>
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:12px;">
            <div class="form-group">
              <label class="form-label" for="new-table-capacity">Seating Capacity *</label>
              <input type="number" id="new-table-capacity" class="form-control" required min="1" max="30" value="4" />
            </div>
            <div class="form-group">
              <label class="form-label" for="new-table-category">Zone / Category *</label>
              <select id="new-table-category" class="form-control" required>
                <option value="indoor">Indoor</option>
                <option value="outdoor">Outdoor</option>
                <option value="rooftop">Rooftop</option>
                <option value="vip">VIP</option>
              </select>
            </div>
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">Create Table</button>
        </div>
      </form>
    `;

    document.getElementById("add-table-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const tableNumber = document.getElementById("new-table-number").value.trim().toUpperCase();
      const seatingCapacity = parseInt(document.getElementById("new-table-capacity").value, 10);
      const category = document.getElementById("new-table-category").value;

      if (!tableNumber) {
        this.showToast("Table number is required.", "warning");
        return;
      }

      try {
        await ApiClient.createTable({
          table_number: tableNumber,
          seating_capacity: Number.isFinite(seatingCapacity) && seatingCapacity > 0 ? seatingCapacity : 4,
          category
        });
        this.closeModal();
        this.showToast(`Table '${tableNumber}' added to floor plan`, "success");
        this.renderTablesView();
      } catch (err) {
        this.showToast(err.message || "Failed to create table", "danger");
      }
    });
  },

  // 4. HOTEL ROOM MANAGEMENT MODULE
  getRoomStatusMeta(status) {
    const map = {
      available: { label: "Available", badge: "badge-success", color: "var(--success)" },
      occupied: { label: "Occupied", badge: "badge-danger", color: "var(--danger)" },
      reserved: { label: "Reserved", badge: "badge-info", color: "var(--info)" },
      cleaning: { label: "Housekeeping", badge: "badge-neutral", color: "var(--text-muted)" },
      maintenance: { label: "Maintenance", badge: "badge-warning", color: "var(--warning)" }
    };
    return map[status] || { label: status || "Unknown", badge: "badge-neutral", color: "var(--text-muted)" };
  },

  async renderRoomsView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading room matrix...</div>`;

    try {
      const [rooms, categories, activeBookings, floorRecords] = await Promise.all([
        ApiClient.getRooms(),
        ApiClient.getRoomCategories(),
        ApiClient.getActiveBookings(),
        typeof ApiClient.getFloors === "function" ? ApiClient.getFloors() : Promise.resolve([])
      ]);

      const bookingByRoomId = {};
      activeBookings.forEach((b) => {
        if (b.room?.id) bookingByRoomId[b.room.id] = b;
      });

      const floorNumbers = Array.isArray(floorRecords) && floorRecords.length > 0
        ? floorRecords.map((f) => f.floor_number)
        : [...new Set(rooms.map((r) => r.floor))];
      const floors = [...new Set([...floorNumbers, ...rooms.map((r) => r.floor)])].sort((a, b) => a - b);

      const prev = this._roomState || {};
      this._roomState = {
        rooms,
        categories,
        floors,
        floorRecords: Array.isArray(floorRecords) ? floorRecords : [],
        activeBookings,
        bookingByRoomId,
        search: prev.search || "",
        floorFilter: prev.floorFilter || "",
        statusFilter: prev.statusFilter || "",
        categoryFilter: prev.categoryFilter || ""
      };
      const availableCount = rooms.filter((r) => r.status === "available").length;
      const occupiedCount = rooms.filter((r) => r.status === "occupied").length;
      const housekeepingCount = rooms.filter((r) => r.status === "cleaning" || r.status === "maintenance").length;

      container.innerHTML = `
        <div class="metrics-grid">
          <div class="metric-card">
            <span class="metric-title">Total Hotel Rooms</span>
            <div class="metric-value">${rooms.length}</div>
            <div class="metric-footer">${categories.length} Room Categories across ${floors.length} Floors</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Available for Check-In</span>
            <div class="metric-value" style="color:var(--success);">${availableCount}</div>
            <div class="metric-footer">Ready for immediate allocation</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Occupied Rooms</span>
            <div class="metric-value" style="color:var(--danger);">${occupiedCount}</div>
            <div class="metric-footer">${activeBookings.length} Active Guest Stay${activeBookings.length === 1 ? "" : "s"}</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Housekeeping &amp; Maintenance</span>
            <div class="metric-value" style="color:var(--warning);">${housekeepingCount}</div>
            <div class="metric-footer">Rooms pending turnover or servicing</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <span class="card-title">Front Desk Room Matrix (${rooms.length} Rooms)</span>
              <div style="font-size:12px; color:var(--text-muted); margin-top:2px;">
                Click an available room to check in a guest, an occupied room to manage stay &amp; folio, or a housekeeping room to update status.
              </div>
            </div>
            <div style="display:flex; gap:8px; align-items:center;">
              ${this.isAdmin() ? `<button type="button" class="btn btn-outline" onclick="App.showFloorsModal()">Floors</button>` : ""}
              ${this.isAdmin() ? `<button type="button" class="btn btn-outline" onclick="App.showRoomCategoriesModal()">Room Categories</button>` : ""}
              ${this.isAdmin() ? `<button type="button" class="btn btn-outline" onclick="App.showAddRoomModal()">+ Add Room</button>` : ""}
              <button class="btn btn-primary" onclick="App.showCheckInModal()">+ Check-in Guest</button>
            </div>
          </div>
          <div class="filter-bar">
            <input
              type="text"
              id="room-search-input"
              class="form-control"
              style="max-width:220px;"
              placeholder="Search room # or guest..."
              value="${this.escapeHtml(this._roomState.search)}"
            />
            <select id="room-floor-filter" class="form-control" style="max-width:150px;">
              <option value="">All Floors</option>
              ${floors.map((f) => `<option value="${f}" ${String(this._roomState.floorFilter) === String(f) ? "selected" : ""}>Floor ${f}</option>`).join("")}
            </select>
            <select id="room-status-filter" class="form-control" style="max-width:170px;">
              <option value="">All Statuses</option>
              ${["available", "occupied", "reserved", "cleaning", "maintenance"].map((st) => `
                <option value="${st}" ${this._roomState.statusFilter === st ? "selected" : ""}>${this.getRoomStatusMeta(st).label}</option>
              `).join("")}
            </select>
            <select id="room-category-filter" class="form-control" style="max-width:200px;">
              <option value="">All Categories</option>
              ${categories.map((c) => `
                <option value="${this.escapeHtml(c.id)}" ${this._roomState.categoryFilter === c.id ? "selected" : ""}>${this.escapeHtml(c.name)}</option>
              `).join("")}
            </select>
          </div>
          <div style="padding:20px;" id="room-matrix-grid-wrap"></div>
        </div>
      `;

      document.getElementById("room-search-input").addEventListener("input", (e) => {
        this._roomState.search = e.target.value;
        this.renderRoomMatrixGrid();
      });
      document.getElementById("room-floor-filter").addEventListener("change", (e) => {
        this._roomState.floorFilter = e.target.value;
        this.renderRoomMatrixGrid();
      });
      document.getElementById("room-status-filter").addEventListener("change", (e) => {
        this._roomState.statusFilter = e.target.value;
        this.renderRoomMatrixGrid();
      });
      document.getElementById("room-category-filter").addEventListener("change", (e) => {
        this._roomState.categoryFilter = e.target.value;
        this.renderRoomMatrixGrid();
      });

      this.renderRoomMatrixGrid();
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger); padding:20px;">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async showFloorsModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can manage floors.", "warning");
      return;
    }

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:36px; text-align:center;">Loading floors...</div>`;

    const renderContent = async () => {
      try {
        const floors = await ApiClient.getFloors();
        if (this._roomState) {
          this._roomState.floorRecords = floors;
          this._roomState.floors = floors.map((f) => f.floor_number);
        }
        container.innerHTML = `
          <div class="modal-header">
            <b>Manage Hotel Floors</b>
            <button style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
          </div>
          <div class="modal-body">
            <h4 style="font-size:13px; margin:0 0 10px 0; color:var(--primary);">Existing Floors (${floors.length})</h4>
            <div style="max-height:220px; overflow-y:auto; border:1px solid #E2E8F0; border-radius:8px; margin-bottom:18px;">
              ${floors.length === 0 ? `
                <div style="padding:16px; text-align:center; color:var(--text-muted); font-size:13px;">No floors configured yet.</div>
              ` : floors.map((f) => `
                <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; padding:10px 12px; border-bottom:1px solid #F1F5F9;">
                  <div>
                    <div style="font-weight:700; font-size:13px; color:var(--primary);">
                      Floor ${f.floor_number}${f.label ? ` <span style="font-weight:500; font-size:12px; color:var(--text-muted);">(${this.escapeHtml(f.label)})</span>` : ""}
                    </div>
                    <div style="font-size:12px; color:var(--text-muted);">${f.room_count} room(s)</div>
                  </div>
                  <button
                    type="button"
                    class="btn btn-outline btn-sm"
                    style="color:#DC2626; border-color:#FCA5A5;"
                    data-remove-floor="${f.floor_number}"
                  >Remove</button>
                </div>
              `).join("")}
            </div>

            <form id="add-floor-form" style="padding:14px; border:1px solid #E2E8F0; border-radius:10px; background:#F8FAFC;">
              <h4 style="font-size:13px; margin:0 0 12px 0; color:var(--primary);">Add New Floor</h4>
              <div class="auth-grid-2">
                <div class="form-group">
                  <label class="form-label" for="new-floor-number">Floor Number *</label>
                  <input type="number" id="new-floor-number" class="form-control" min="0" max="200" required placeholder="e.g. 4" />
                </div>
                <div class="form-group">
                  <label class="form-label" for="new-floor-label">Label (Optional)</label>
                  <input type="text" id="new-floor-label" class="form-control" maxlength="60" placeholder="e.g. Penthouse / 4th Floor" />
                </div>
              </div>
              <div style="display:flex; justify-content:flex-end;">
                <button type="submit" id="add-floor-submit-btn" class="btn btn-primary">+ Add Floor</button>
              </div>
            </form>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline" onclick="App.closeModal()">Close</button>
          </div>
        `;

        container.querySelectorAll("[data-remove-floor]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const floorNum = btn.getAttribute("data-remove-floor");
            if (!confirm(`Remove Floor ${floorNum}?`)) return;
            btn.disabled = true;
            btn.textContent = "Removing...";
            try {
              await ApiClient.deleteFloor(floorNum);
              this.showToast(`Removed Floor ${floorNum}`, "success");
              await renderContent();
              await this.renderRoomsView();
            } catch (err) {
              this.showToast(`Failed: ${err.message}`, "danger");
              btn.disabled = false;
              btn.textContent = "Remove";
            }
          });
        });

        document.getElementById("add-floor-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const submitBtn = document.getElementById("add-floor-submit-btn");
          submitBtn.disabled = true;
          submitBtn.textContent = "Adding...";
          try {
            const floorNumber = parseInt(document.getElementById("new-floor-number").value, 10);
            const label = document.getElementById("new-floor-label").value.trim() || null;
            await ApiClient.createFloor({ floor_number: floorNumber, label });
            this.showToast(`Floor ${floorNumber} added!`, "success");
            await renderContent();
            await this.renderRoomsView();
          } catch (err) {
            this.showToast(`Failed: ${err.message}`, "danger");
            submitBtn.disabled = false;
            submitBtn.textContent = "+ Add Floor";
          }
        });
      } catch (err) {
        container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
      }
    };

    await renderContent();
  },

  async showRoomCategoriesModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can manage room categories.", "warning");
      return;
    }

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:36px; text-align:center;">Loading room categories...</div>`;

    const renderContent = async () => {
      try {
        const categories = await ApiClient.getRoomCategories();
        if (this._roomState) {
          this._roomState.categories = categories;
        }
        container.innerHTML = `
          <div class="modal-header">
            <b>Manage Room Categories</b>
            <button style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
          </div>
          <div class="modal-body">
            <h4 style="font-size:13px; margin:0 0 10px 0; color:var(--primary);">Existing Categories (${categories.length})</h4>
            <div style="max-height:220px; overflow-y:auto; border:1px solid #E2E8F0; border-radius:8px; margin-bottom:18px;">
              ${categories.length === 0 ? `
                <div style="padding:16px; text-align:center; color:var(--text-muted); font-size:13px;">No room categories found.</div>
              ` : categories.map((c) => `
                <div style="display:flex; justify-content:space-between; align-items:center; gap:10px; padding:10px 12px; border-bottom:1px solid #F1F5F9;">
                  <div>
                    <div style="font-weight:700; font-size:13px; color:var(--primary);">
                      ${this.escapeHtml(c.name)}
                      <span style="font-weight:500; font-size:11px; color:var(--text-muted); margin-left:6px;">(${this.escapeHtml(c.code)})</span>
                    </div>
                    <div style="font-size:12px; color:var(--text-muted);">
                      ${this.formatPaise(c.base_price_paise)}/night · GST ${Number(c.tax_rate_percent || 0)}% · Max ${c.max_adults || 2}A/${c.max_children || 1}C
                    </div>
                  </div>
                  <button
                    type="button"
                    class="btn btn-outline btn-sm"
                    style="color:#DC2626; border-color:#FCA5A5;"
                    data-remove-cat-id="${this.escapeHtml(c.id)}"
                    data-remove-cat-name="${this.escapeHtml(c.name)}"
                  >Remove</button>
                </div>
              `).join("")}
            </div>

            <form id="add-room-category-form" style="padding:14px; border:1px solid #E2E8F0; border-radius:10px; background:#F8FAFC;">
              <h4 style="font-size:13px; margin:0 0 12px 0; color:var(--primary);">Add New Room Category</h4>
              <div class="auth-grid-2">
                <div class="form-group">
                  <label class="form-label" for="new-cat-name">Category Name *</label>
                  <input type="text" id="new-cat-name" class="form-control" placeholder="e.g. Super Deluxe" required />
                </div>
                <div class="form-group">
                  <label class="form-label" for="new-cat-code">Category Code *</label>
                  <input type="text" id="new-cat-code" class="form-control" placeholder="e.g. SUPER_DELUXE" required />
                </div>
              </div>
              <div class="auth-grid-2">
                <div class="form-group">
                  <label class="form-label" for="new-cat-price">Nightly Rate (₹) *</label>
                  <input type="number" id="new-cat-price" class="form-control" min="0" step="1" placeholder="e.g. 3500" required />
                </div>
                <div class="form-group">
                  <label class="form-label" for="new-cat-tax">GST Rate (%)</label>
                  <input type="number" id="new-cat-tax" class="form-control" min="0" max="100" step="0.5" value="5" required />
                </div>
              </div>
              <div class="auth-grid-2">
                <div class="form-group">
                  <label class="form-label" for="new-cat-adults">Max Adults</label>
                  <input type="number" id="new-cat-adults" class="form-control" min="1" max="20" value="2" required />
                </div>
                <div class="form-group">
                  <label class="form-label" for="new-cat-children">Max Children</label>
                  <input type="number" id="new-cat-children" class="form-control" min="0" max="20" value="1" required />
                </div>
              </div>
              <div class="form-group" style="margin-bottom:12px;">
                <label class="form-label" for="new-cat-desc">Description (Optional)</label>
                <input type="text" id="new-cat-desc" class="form-control" placeholder="Brief description of room category" />
              </div>
              <div style="display:flex; justify-content:flex-end;">
                <button type="submit" id="add-cat-submit-btn" class="btn btn-primary">+ Add Category</button>
              </div>
            </form>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline" onclick="App.closeModal()">Close</button>
          </div>
        `;

        const nameInput = document.getElementById("new-cat-name");
        const codeInput = document.getElementById("new-cat-code");
        let codeTouched = false;
        codeInput.addEventListener("input", () => { codeTouched = true; });
        nameInput.addEventListener("input", () => {
          if (!codeTouched) {
            codeInput.value = nameInput.value
              .trim()
              .toUpperCase()
              .replace(/[^A-Z0-9]+/g, "_")
              .replace(/^_+|_+$/g, "");
          }
        });

        container.querySelectorAll("[data-remove-cat-id]").forEach((btn) => {
          btn.addEventListener("click", async () => {
            const catId = btn.getAttribute("data-remove-cat-id");
            const catName = btn.getAttribute("data-remove-cat-name");
            if (!confirm(`Remove room category "${catName}"?`)) return;
            btn.disabled = true;
            btn.textContent = "Removing...";
            try {
              await ApiClient.deleteRoomCategory(catId);
              this.showToast(`Removed room category "${catName}"`, "success");
              await renderContent();
              await this.renderRoomsView();
            } catch (err) {
              this.showToast(`Failed: ${err.message}`, "danger");
              btn.disabled = false;
              btn.textContent = "Remove";
            }
          });
        });

        document.getElementById("add-room-category-form").addEventListener("submit", async (e) => {
          e.preventDefault();
          const submitBtn = document.getElementById("add-cat-submit-btn");
          submitBtn.disabled = true;
          submitBtn.textContent = "Adding...";
          try {
            const priceRupees = parseFloat(document.getElementById("new-cat-price").value || "0");
            const taxRate = parseFloat(document.getElementById("new-cat-tax").value || "5");
            const maxAdults = parseInt(document.getElementById("new-cat-adults").value || "2", 10);
            const maxChildren = parseInt(document.getElementById("new-cat-children").value || "1", 10);
            const description = document.getElementById("new-cat-desc").value.trim() || null;

            await ApiClient.createRoomCategory({
              name: nameInput.value.trim(),
              code: codeInput.value.trim().toUpperCase(),
              description,
              base_price_paise: Math.max(0, Math.round(priceRupees * 100)),
              tax_rate_percent: Number.isFinite(taxRate) ? taxRate : 5.0,
              max_adults: Number.isFinite(maxAdults) ? maxAdults : 2,
              max_children: Number.isFinite(maxChildren) ? maxChildren : 1,
              facilities: []
            });
            this.showToast(`Room category "${nameInput.value.trim()}" added!`, "success");
            await renderContent();
            await this.renderRoomsView();
          } catch (err) {
            this.showToast(`Failed: ${err.message}`, "danger");
            submitBtn.disabled = false;
            submitBtn.textContent = "+ Add Category";
          }
        });
      } catch (err) {
        container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
      }
    };

    await renderContent();
  },

  async showAddRoomModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can add rooms.", "warning");
      return;
    }

    let categories = this._roomState?.categories || [];
    if (!categories.length) {
      try {
        categories = await ApiClient.getRoomCategories();
      } catch (err) {
        this.showToast(`Failed to load room categories: ${err.message}`, "danger");
        return;
      }
    }

    if (!categories.length) {
      this.showToast("No room categories found. Please create a room category first.", "warning");
      return;
    }

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";

    container.innerHTML = `
      <div class="modal-header">
        <b>Add New Hotel Room</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="add-room-form">
        <div class="modal-body">
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:12px;">
            <div class="form-group">
              <label class="form-label" for="new-room-number">Room Number *</label>
              <input type="text" id="new-room-number" class="form-control" required maxlength="20" placeholder="e.g. 104, 302" />
            </div>
            <div class="form-group">
              <label class="form-label" for="new-room-floor">Floor *</label>
              ${(this._roomState?.floors?.length || 0) > 0 ? `
                <select id="new-room-floor" class="form-control" required>
                  ${this._roomState.floors.map((f) => `<option value="${f}">Floor ${f}</option>`).join("")}
                </select>
              ` : `
                <input type="number" id="new-room-floor" class="form-control" required min="0" max="100" value="1" />
              `}
            </div>
          </div>
          <div class="form-group">
            <label class="form-label" for="new-room-category">Room Category *</label>
            <select id="new-room-category" class="form-control" required>
              ${categories.map((c) => `
                <option value="${this.escapeHtml(c.id)}">${this.escapeHtml(c.name)} (${this.formatPaise(c.base_price_paise)}/night)</option>
              `).join("")}
            </select>
          </div>
          <div class="form-group">
            <label class="form-label" for="new-room-notes">Notes (Optional)</label>
            <input type="text" id="new-room-notes" class="form-control" placeholder="e.g. Corner room, Balcony view" />
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">Create Room</button>
        </div>
      </form>
    `;

    document.getElementById("add-room-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const roomNumber = document.getElementById("new-room-number").value.trim().toUpperCase();
      const floor = parseInt(document.getElementById("new-room-floor").value, 10);
      const categoryId = document.getElementById("new-room-category").value;
      const notes = document.getElementById("new-room-notes").value.trim();

      if (!roomNumber) {
        this.showToast("Room number is required.", "warning");
        return;
      }

      try {
        await ApiClient.createRoom({
          room_number: roomNumber,
          floor: Number.isFinite(floor) ? floor : 1,
          category_id: categoryId,
          notes: notes || null
        });
        this.closeModal();
        this.showToast(`Room '${roomNumber}' added to directory`, "success");
        this.renderRoomsView();
      } catch (err) {
        this.showToast(err.message || "Failed to create room", "danger");
      }
    });
  },

  async showEditRoomModal(roomId) {
    if (!this.isAdmin()) {
      this.showToast("Only admins can edit room category or price.", "warning");
      return;
    }

    const room = (this._roomState?.rooms || []).find((r) => r.id === roomId);
    if (!room) {
      this.showToast("Room details not found.", "danger");
      return;
    }

    let categories = this._roomState?.categories || [];
    if (!categories.length) {
      try {
        categories = await ApiClient.getRoomCategories();
      } catch (err) {
        this.showToast(`Failed to load room categories: ${err.message}`, "danger");
        return;
      }
    }

    const currentCat = categories.find((c) => c.id === room.category_id) || categories[0];
    const initialPrice = currentCat ? (Number(currentCat.base_price_paise || 0) / 100).toFixed(2) : "0.00";

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";

    container.innerHTML = `
      <div class="modal-header">
        <b>Edit Room ${this.escapeHtml(room.room_number)}</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="edit-room-form">
        <div class="modal-body">
          <div class="form-group">
            <label class="form-label" for="edit-room-category">Room Category *</label>
            <select id="edit-room-category" class="form-control" required>
              ${categories.map((c) => `
                <option value="${this.escapeHtml(c.id)}" ${c.id === room.category_id ? "selected" : ""}>
                  ${this.escapeHtml(c.name)} (${this.formatPaise(c.base_price_paise)}/night)
                </option>
              `).join("")}
            </select>
          </div>
          <div class="form-group">
            <label class="form-label" for="edit-room-price">Per Night Price (₹) *</label>
            <input type="number" id="edit-room-price" class="form-control" required min="0" step="0.01" value="${initialPrice}" />
            <small style="color:var(--text-muted); font-size:11px;">Updating the price updates the nightly rate for the selected room category.</small>
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">Save Changes</button>
        </div>
      </form>
    `;

    const categorySelect = document.getElementById("edit-room-category");
    const priceInput = document.getElementById("edit-room-price");
    categorySelect.addEventListener("change", () => {
      const selected = categories.find((c) => c.id === categorySelect.value);
      if (selected) {
        priceInput.value = (Number(selected.base_price_paise || 0) / 100).toFixed(2);
      }
    });

    document.getElementById("edit-room-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const newCategoryId = categorySelect.value;
      const priceRupees = parseFloat(priceInput.value);
      if (!Number.isFinite(priceRupees) || priceRupees < 0) {
        this.showToast("Please enter a valid per-night price.", "warning");
        return;
      }

      const newPricePaise = Math.round(priceRupees * 100);
      const selectedCat = categories.find((c) => c.id === newCategoryId);

      try {
        if (newCategoryId !== room.category_id) {
          await ApiClient.updateRoom(room.id, { category_id: newCategoryId });
        }
        if (selectedCat && newPricePaise !== Number(selectedCat.base_price_paise)) {
          await ApiClient.updateRoomCategory(newCategoryId, { base_price_paise: newPricePaise });
        }
        this.closeModal();
        this.showToast(`Room ${room.room_number} updated successfully`, "success");
        this.renderRoomsView();
      } catch (err) {
        this.showToast(err.message || "Failed to update room", "danger");
      }
    });
  },

  renderRoomMatrixGrid() {
    const wrap = document.getElementById("room-matrix-grid-wrap");
    if (!wrap || !this._roomState) return;

    const { rooms, bookingByRoomId, search, floorFilter, statusFilter, categoryFilter } = this._roomState;
    const q = search.trim().toLowerCase();

    const filtered = rooms.filter((r) => {
      if (floorFilter && String(r.floor) !== String(floorFilter)) return false;
      if (statusFilter && r.status !== statusFilter) return false;
      if (categoryFilter && r.category_id !== categoryFilter) return false;
      if (!q) return true;
      const booking = bookingByRoomId[r.id];
      const haystack = `${r.room_number} ${r.category?.name || ""} ${booking?.customer?.name || ""} ${booking?.booking_code || ""}`.toLowerCase();
      return haystack.includes(q);
    });

    if (filtered.length === 0) {
      wrap.innerHTML = `<div style="text-align:center; padding:32px; color:var(--text-muted);">No rooms match the selected filters.</div>`;
      return;
    }

    wrap.innerHTML = `
      <div class="room-grid">
        ${filtered.map((r) => {
          const meta = this.getRoomStatusMeta(r.status);
          const booking = bookingByRoomId[r.id];
          const ratePaise = r.category ? r.category.base_price_paise : 250000;
          return `
            <div class="grid-card ${this.escapeHtml(r.status)}" onclick="App.onRoomClick('${this.escapeHtml(r.id)}', '${this.escapeHtml(r.status)}', '${this.escapeHtml(r.room_number)}')">
              <div style="display:flex; justify-content:space-between; align-items:center; gap:6px;">
                <b style="font-size:18px;">Room ${this.escapeHtml(r.room_number)}</b>
                <span class="badge badge-neutral">Floor ${r.floor}</span>
              </div>
              <div style="font-size:12px; color:var(--text-muted);">${this.escapeHtml(r.category ? r.category.name : "Deluxe")}</div>
              ${booking ? `
                <div style="font-size:12px; color:var(--primary); font-weight:600;">
                  ${this.escapeHtml(booking.customer?.name || "Guest")}
                  <span style="display:block; font-size:11px; font-weight:500; color:var(--text-muted);">${this.escapeHtml(booking.booking_code)}</span>
                </div>
              ` : ""}
              <div style="margin-top:auto; display:flex; align-items:center; justify-content:space-between; gap:8px; font-size:12px; font-weight:600; flex-wrap:wrap;">
                <span style="color:${meta.color};">● ${this.escapeHtml(meta.label)}${r.status === "available" ? ` (${this.formatPaise(ratePaise)}/night)` : ""}</span>
                <div style="display:flex; align-items:center; gap:6px;">
                  ${r.status === "cleaning" || r.status === "maintenance" ? `
                    <button type="button" class="btn btn-primary btn-sm" style="padding:4px 8px; font-size:11px;" onclick="event.stopPropagation(); App.quickMarkRoomAvailable('${this.escapeHtml(r.id)}', '${this.escapeHtml(r.room_number)}')">Mark Available</button>
                  ` : ""}
                  ${this.isAdmin() ? `
                    <button type="button" class="btn btn-outline btn-sm" style="padding:3px 8px; font-size:11px;" onclick="event.stopPropagation(); App.showEditRoomModal('${this.escapeHtml(r.id)}')">Edit</button>
                  ` : ""}
                  ${this.isAdmin() && r.status !== "occupied" && r.status !== "reserved" ? `
                    <button type="button" class="btn btn-danger-outline btn-sm" style="padding:3px 8px; font-size:11px;" onclick="event.stopPropagation(); App.confirmRemoveRoom('${this.escapeHtml(r.id)}', '${this.escapeHtml(r.room_number)}')">Remove</button>
                  ` : ""}
                </div>
              </div>
            </div>
          `;
        }).join("")}
      </div>
    `;
  },

  async onRoomClick(roomId, status, roomNumber) {
    if (status === "occupied") {
      const activeBookings = await ApiClient.getActiveBookings();
      const b = activeBookings.find((x) => x.room.id === roomId);
      if (b) {
        this.showFolioModal({ room_booking_id: b.id });
      } else {
        this.showRoomStatusModal(roomId);
      }
    } else if (status === "available") {
      this.showCheckInModal(roomId);
    } else {
      this.showRoomStatusModal(roomId);
    }
  },

  // 4B. ROOM BOOKINGS & GUEST STAYS MODULE
  async renderRoomBookingsView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading active room bookings...</div>`;

    try {
      const [bookings, rooms] = await Promise.all([
        ApiClient.getActiveBookings(),
        ApiClient.getRooms()
      ]);

      this._roomBookingsState = {
        bookings,
        rooms,
        search: this._roomBookingsState?.search || ""
      };

      const totalAdvancePaise = bookings.reduce((sum, b) => sum + Number(b.advance_paid_paise || 0), 0);
      const availableRoomsCount = rooms.filter((r) => r.status === "available").length;

      container.innerHTML = `
        <div class="metrics-grid">
          <div class="metric-card">
            <span class="metric-title">Active Room Stays</span>
            <div class="metric-value">${bookings.length}</div>
            <div class="metric-footer">Currently checked-in guests</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Advance Deposits Held</span>
            <div class="metric-value" style="color:var(--success);">${this.formatPaise(totalAdvancePaise)}</div>
            <div class="metric-footer">Across active room bookings</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Available Rooms</span>
            <div class="metric-value" style="color:var(--info);">${availableRoomsCount}</div>
            <div class="metric-footer">Ready for new check-in or transfer</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <div>
              <span class="card-title">Active Room Bookings &amp; Stays (${bookings.length})</span>
              <div style="font-size:12px; color:var(--text-muted); margin-top:2px;">
                Manage guest stays, incidental room charges, room transfers, and live room folios.
              </div>
            </div>
            <button class="btn btn-primary" onclick="App.showCheckInModal()">+ Check-in Guest</button>
          </div>
          <div class="filter-bar">
            <input
              type="text"
              id="room-bookings-search"
              class="form-control"
              style="max-width:280px;"
              placeholder="Search booking #, room #, guest or phone..."
              value="${this.escapeHtml(this._roomBookingsState.search)}"
            />
          </div>
          <div id="room-bookings-table-wrap"></div>
        </div>
      `;

      document.getElementById("room-bookings-search").addEventListener("input", (e) => {
        this._roomBookingsState.search = e.target.value;
        this.renderRoomBookingsTable();
      });

      this.renderRoomBookingsTable();
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger); padding:20px;">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  renderRoomBookingsTable() {
    const wrap = document.getElementById("room-bookings-table-wrap");
    if (!wrap || !this._roomBookingsState) return;

    const q = this._roomBookingsState.search.trim().toLowerCase();
    const filtered = this._roomBookingsState.bookings.filter((b) => {
      if (!q) return true;
      const haystack = `${b.booking_code} ${b.room?.room_number || ""} ${b.room?.category?.name || ""} ${b.customer?.name || ""} ${b.customer?.phone || ""}`.toLowerCase();
      return haystack.includes(q);
    });

    if (filtered.length === 0) {
      wrap.innerHTML = `
        <div style="padding:36px 20px; text-align:center; color:var(--text-muted);">
          ${this._roomBookingsState.bookings.length === 0 ? "No active room bookings right now." : "No active room bookings match your search."}
        </div>
      `;
      return;
    }

    wrap.innerHTML = `
      <div class="table-responsive">
        <table class="data-table">
          <thead>
            <tr>
              <th>Booking #</th>
              <th>Room</th>
              <th>Guest Details</th>
              <th>Check-In / Expected Out</th>
              <th>Occupancy</th>
              <th>Tariff / Night</th>
              <th>Advance Paid</th>
              <th>Room Actions</th>
            </tr>
          </thead>
          <tbody>
            ${filtered.map((b) => `
              <tr>
                <td><b>${this.escapeHtml(b.booking_code)}</b></td>
                <td>
                  <b>Room ${this.escapeHtml(b.room?.room_number || "-")}</b>
                  <div style="font-size:11px; color:var(--text-muted);">${this.escapeHtml(b.room?.category?.name || "Standard")} · Floor ${b.room?.floor ?? "-"}</div>
                </td>
                <td>
                  <div style="font-weight:600; color:var(--primary);">${this.escapeHtml(b.customer?.name || "Guest")}</div>
                  <div style="font-size:11px; color:var(--text-muted);">${this.escapeHtml(b.customer?.phone || "-")}</div>
                </td>
                <td>
                  <div>In: ${new Date(b.check_in_time).toLocaleDateString()}</div>
                  <div style="font-size:11px; color:var(--text-muted);">Out: ${new Date(b.expected_check_out_time).toLocaleDateString()}</div>
                </td>
                <td>
                  <div>${b.adults_count} Adult${b.adults_count === 1 ? "" : "s"}${b.children_count ? `, ${b.children_count} Child${b.children_count === 1 ? "" : "ren"}` : ""}</div>
                  ${(b.male_count || b.female_count) ? `<div style="font-size:11px; color:var(--text-muted);">${b.male_count || 0} Male, ${b.female_count || 0} Female</div>` : ""}
                </td>
                <td><b>${this.formatPaise(b.daily_rate_paise)}</b></td>
                <td><span style="color:var(--success); font-weight:600;">${this.formatPaise(b.advance_paid_paise)}</span></td>
                <td>
                  <div style="display:flex; gap:6px; flex-wrap:wrap;">
                    <button class="btn btn-accent btn-sm" onclick="App.showCheckOutModal('${this.escapeHtml(b.id)}')">Check Out</button>
                    <button class="btn btn-primary btn-sm" onclick="App.showFolioModal({ room_booking_id: '${this.escapeHtml(b.id)}' })">Room Folio</button>
                    <button class="btn btn-outline btn-sm" onclick="App.showRoomChargeModal('${this.escapeHtml(b.id)}')">+ Charge</button>
                    <button class="btn btn-outline btn-sm" onclick="App.showTransferRoomModal('${this.escapeHtml(b.id)}')">Transfer</button>
                  </div>
                </td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  },

  // 4C. HOUSEKEEPING, ROOM STATUS & TARIFFS MODULE
  async renderRoomStatusView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading room status &amp; tariffs...</div>`;

    try {
      const [rooms, categories] = await Promise.all([
        ApiClient.getRooms(),
        ApiClient.getRoomCategories()
      ]);

      this._roomStatusList = rooms;

      container.innerHTML = `
        <div class="card">
          <div class="card-header">
            <div>
              <span class="card-title">Room Housekeeping &amp; Availability Status (${rooms.length} Rooms)</span>
              <div style="font-size:12px; color:var(--text-muted); margin-top:2px;">
                Update housekeeping readiness, reservations, maintenance notes, and room availability.
              </div>
            </div>
          </div>
          <div class="table-responsive">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Room #</th>
                  <th>Floor</th>
                  <th>Category</th>
                  <th>Nightly Rate</th>
                  <th>Status</th>
                  <th>Notes</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody>
                ${rooms.map((r) => {
                  const meta = this.getRoomStatusMeta(r.status);
                  const ratePaise = r.category ? r.category.base_price_paise : 250000;
                  return `
                    <tr>
                      <td><b>Room ${this.escapeHtml(r.room_number)}</b></td>
                      <td>Floor ${r.floor}</td>
                      <td>${this.escapeHtml(r.category?.name || "Standard")}</td>
                      <td><b>${this.formatPaise(ratePaise)}</b></td>
                      <td><span class="badge ${meta.badge}">${this.escapeHtml(meta.label)}</span></td>
                      <td style="color:var(--text-muted); font-size:12px;">${this.escapeHtml(r.notes || "—")}</td>
                      <td>
                        <div style="display:flex; gap:6px; flex-wrap:wrap;">
                          ${r.status === "cleaning" || r.status === "maintenance" ? `
                            <button class="btn btn-primary btn-sm" onclick="App.quickMarkRoomAvailable('${this.escapeHtml(r.id)}', '${this.escapeHtml(r.room_number)}')">Mark Available</button>
                          ` : ""}
                          ${r.status !== "occupied" ? `
                            <button class="btn btn-outline btn-sm" onclick="App.showRoomStatusModal('${this.escapeHtml(r.id)}')">Update Status</button>
                          ` : `
                            <button class="btn btn-outline btn-sm" onclick="App.onRoomClick('${this.escapeHtml(r.id)}', 'occupied', '${this.escapeHtml(r.room_number)}')">View Stay</button>
                          `}
                        </div>
                      </td>
                    </tr>
                  `;
                }).join("")}
              </tbody>
            </table>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Room Categories &amp; Tariff Schedule (${categories.length})</span>
          </div>
          <div class="table-responsive">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Category</th>
                  <th>Code</th>
                  <th>Base Rate / Night</th>
                  <th>GST %</th>
                  <th>Max Occupancy</th>
                  <th>Facilities</th>
                </tr>
              </thead>
              <tbody>
                ${categories.map((c) => `
                  <tr>
                    <td>
                      <div style="font-weight:600; color:var(--primary);">${this.escapeHtml(c.name)}</div>
                      ${c.description ? `<div style="font-size:11px; color:var(--text-muted); margin-top:2px;">${this.escapeHtml(c.description)}</div>` : ""}
                    </td>
                    <td><span class="badge badge-neutral">${this.escapeHtml(c.code)}</span></td>
                    <td><b>${this.formatPaise(c.base_price_paise)}</b></td>
                    <td>${c.tax_rate_percent}%</td>
                    <td>${c.max_adults} Adults, ${c.max_children} Child${c.max_children === 1 ? "" : "ren"}</td>
                    <td>
                      <div class="tag-list">
                        ${(c.facilities || []).map((f) => `<span class="tag-pill" style="background:#F1F5F9; color:#334155;">${this.escapeHtml(f)}</span>`).join("")}
                      </div>
                    </td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger); padding:20px;">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async quickMarkRoomAvailable(roomId, roomNumber) {
    try {
      await ApiClient.updateRoomStatus(roomId, { status: "available" });
      this.showToast(`Room ${roomNumber} marked Available`, "success");
      this.navigate(this.activeModule);
    } catch (err) {
      this.showToast(err.message || "Failed to update room status", "danger");
    }
  },

  async markRoomAvailableFromCheckout(roomId, roomNumber) {
    const btn = document.getElementById("receipt-mark-available-btn");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Updating...";
    }
    try {
      await ApiClient.updateRoomStatus(roomId, { status: "available" });
      this.showToast(`Room ${roomNumber} marked Available`, "success");
      if (btn) {
        btn.textContent = "✓ Room Available";
      }
      this.navigate(this.activeModule);
    } catch (err) {
      this.showToast(err.message || "Failed to update room status", "danger");
      if (btn) {
        btn.disabled = false;
        btn.textContent = "✓ Mark Room Available";
      }
    }
  },

  async markTableAvailableFromBilling(tableId, tableNumber) {
    const btn = document.getElementById("receipt-mark-table-available-btn");
    if (btn) {
      btn.disabled = true;
      btn.textContent = "Updating...";
    }
    try {
      await ApiClient.updateTableStatus(tableId, "available");
      this.showToast(`Table ${tableNumber || ""} marked Available`.trim(), "success");
      if (btn) {
        btn.textContent = "✓ Table Available";
      }
      this.navigate(this.activeModule);
    } catch (err) {
      this.showToast(err.message || "Failed to update table status", "danger");
      if (btn) {
        btn.disabled = false;
        btn.textContent = "✓ Mark Table Available";
      }
    }
  },

  // 5. MENU MANAGEMENT MODULE (Unified Food Menu + Disease & Menu Administration)
  async renderMenuView() {
    await this.renderMenuCatalogWorkspace();
  },

  async toggleItem(id, newState) {
    try {
      await ApiClient.toggleItemAvailability(id, newState);
      await this.renderMenuCatalogWorkspace({ silent: true });
    } catch (err) {
      this.showToast(`Failed to update availability: ${err.message}`, "danger");
    }
  },

  async renderMenuCatalogWorkspace(options = {}) {
    const container = document.getElementById("view-content");
    const silent = Boolean(options.silent) && Boolean(document.getElementById("admin-menu-details-card"));
    if (!silent) {
      container.innerHTML = `<div style="text-align:center; padding:40px;">Loading menu catalog and disease rules...</div>`;
    }

    try {
      const [items, categories, filterCategories, stations] = await Promise.all([
        ApiClient.getMenuItems(),
        ApiClient.getMenuCategories(),
        ApiClient.getMenuCategories({ nonEmptyOnly: true }),
        ApiClient.getKitchenStations()
      ]);

      const prev = this._adminState || {};
      const prevCatFilter = prev.menuCategoryFilter || "";
      const activeCatFilter = prevCatFilter && filterCategories.some((c) => c.id === prevCatFilter)
        ? prevCatFilter
        : "";
      this._adminState = {
        diseases: [],
        items: items,
        totalDishes: items.length,
        categories,
        filterCategories,
        stations,
        selectedDiseaseId: "",
        diseaseRuleFilter: "all",
        menuSearch: prev.menuSearch || "",
        menuCategoryFilter: activeCatFilter
      };

      if (!document.getElementById("admin-menu-details-card")) {
        container.innerHTML = `
          <div class="card" id="admin-menu-details-card">
            <div class="card-header" id="admin-menu-details-header"></div>
            <div class="filter-bar" id="admin-menu-filter-bar"></div>
            <div class="menu-section-counts-bar" id="admin-menu-section-counts"></div>
            <div id="admin-menu-table-wrap"></div>
          </div>
        `;
      }

      this.renderAdminMenuSection();
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger); padding:20px;">Failed to load menu catalog: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  selectAdminDisease(diseaseId) {
    if (!this._adminState) return;
    this._adminState.selectedDiseaseId = diseaseId || "";
    this.renderAdminMenuSection();
  },

  renderAdminMenuSection() {
    const header = document.getElementById("admin-menu-details-header");
    const filterBar = document.getElementById("admin-menu-filter-bar");
    if (!header || !filterBar || !this._adminState) return;

    const isAdmin = this.isAdmin();

    header.innerHTML = `
      <div>
        <span class="card-title">
          Menu Catalog &amp; Price Details &mdash; Total Dishes: ${this._adminState.totalDishes ?? this._adminState.items.length}
        </span>
        <div style="font-size:12px; color:var(--text-muted); margin-top:2px;">
          ${isAdmin
            ? "Manage dish prices, categories, kitchen stations, GST rates, and stock availability."
            : "Browse dish prices, categories, and stock availability."}
        </div>
      </div>
      ${isAdmin ? `
        <div class="admin-actions-row">
          <button type="button" class="btn btn-outline btn-sm" onclick="App.showGstSettingsModal()">GST Rate Settings</button>
          <button type="button" class="btn btn-outline btn-sm" onclick="App.showImportMenuPdfModal()">📄 Import Menu PDF</button>
          ${this._lastUnresolvedImportJob && ((this._lastUnresolvedImportJob.unresolved_items_count || 0) > 0 || (this._lastUnresolvedImportJob.failed_pages || 0) > 0) ? `
            <button type="button" class="btn btn-outline btn-sm" style="border-color:#F59E0B; color:#B45309;" onclick="App.openLastUnresolvedImport()">
              Unresolved PDF Items (${this._lastUnresolvedImportJob.unresolved_items_count || 0})
            </button>
          ` : ""}
          <button type="button" class="btn btn-outline btn-sm" onclick="App.showManageCategoriesModal()">Manage Categories</button>
          ${this._adminState.items.length > 0 ? `<button type="button" class="btn btn-danger-outline btn-sm" onclick="App.confirmDeleteAllMenuItems()">Delete All Items</button>` : ""}
          <button type="button" class="btn btn-outline btn-sm" onclick="App.showCategoryModal()">+ Add Category</button>
          <button type="button" class="btn btn-accent btn-sm" onclick="App.showMenuItemModal()">+ Add Menu Item</button>
        </div>
      ` : ""}
    `;

    const filterCats = this._adminState.filterCategories || [];
    const totalDishes = this._adminState.totalDishes ?? this._adminState.items.length;
    const countByCatId = this._getAdminCategoryCounts();

    filterBar.innerHTML = `
      <input
        type="text"
        id="admin-menu-search"
        class="form-control"
        style="max-width:240px;"
        placeholder="Search dish name or code..."
        value="${this.escapeHtml(this._adminState.menuSearch)}"
      />
      <select id="admin-menu-category-filter" class="form-control" style="max-width:260px;">
        <option value="">All Categories (${filterCats.length}) &mdash; ${totalDishes} Dishes</option>
        ${filterCats.map((c) => {
          const cnt = countByCatId[c.id] ?? c.item_count ?? 0;
          return `
            <option value="${this.escapeHtml(c.id)}" ${this._adminState.menuCategoryFilter === c.id ? "selected" : ""}>
              ${this.escapeHtml(c.name)} (${cnt})
            </option>
          `;
        }).join("")}
      </select>
      <span id="admin-menu-showing-summary" class="menu-showing-summary"></span>
    `;

    this._renderAdminSectionCountsBar(countByCatId);

    document.getElementById("admin-menu-search").addEventListener("input", (e) => {
      this._adminState.menuSearch = e.target.value;
      this.renderAdminMenuTable();
    });
    document.getElementById("admin-menu-category-filter").addEventListener("change", (e) => {
      this.selectAdminMenuCategory(e.target.value);
    });

    this.renderAdminMenuTable();
  },

  _getAdminCategoryCounts() {
    const counts = {};
    const items = this._adminState?.items || [];
    items.forEach((it) => {
      if (it.category_id) {
        counts[it.category_id] = (counts[it.category_id] || 0) + 1;
      }
    });
    return counts;
  },

  _renderAdminSectionCountsBar(countByCatId = null) {
    const bar = document.getElementById("admin-menu-section-counts");
    if (!bar || !this._adminState) return;

    const filterCats = this._adminState.filterCategories || [];
    const totalDishes = this._adminState.totalDishes ?? this._adminState.items.length;
    const activeCatId = this._adminState.menuCategoryFilter || "";
    const counts = countByCatId || this._getAdminCategoryCounts();

    bar.innerHTML = `
      <button type="button" class="menu-section-chip ${activeCatId === "" ? "active" : ""}" data-category-id="">
        <span>All Dishes</span>
        <span class="menu-section-chip-count">${totalDishes}</span>
      </button>
      ${filterCats.map((c) => {
        const cnt = counts[c.id] ?? c.item_count ?? 0;
        const isActive = activeCatId === c.id;
        return `
          <button type="button" class="menu-section-chip ${isActive ? "active" : ""}" data-category-id="${this.escapeHtml(c.id)}">
            <span>${this.escapeHtml(c.name)}</span>
            <span class="menu-section-chip-count">${cnt}</span>
          </button>
        `;
      }).join("")}
    `;

    bar.querySelectorAll(".menu-section-chip").forEach((btn) => {
      btn.addEventListener("click", () => {
        this.selectAdminMenuCategory(btn.getAttribute("data-category-id") || "");
      });
    });
  },

  selectAdminMenuCategory(categoryId) {
    if (!this._adminState) return;
    this._adminState.menuCategoryFilter = categoryId || "";
    const selectEl = document.getElementById("admin-menu-category-filter");
    if (selectEl) {
      selectEl.value = this._adminState.menuCategoryFilter;
    }
    this._renderAdminSectionCountsBar();
    this.renderAdminMenuTable();
  },

  renderAdminMenuTable() {
    const wrap = document.getElementById("admin-menu-table-wrap");
    if (!wrap || !this._adminState) return;

    const q = this._adminState.menuSearch.trim().toLowerCase();
    const catFilter = this._adminState.menuCategoryFilter;
    const selectedDisease = this._adminState.diseases.find((d) => d.id === this._adminState.selectedDiseaseId) || null;
    const ruleByItemId = {};
    if (selectedDisease) {
      (selectedDisease.menu_rules || []).forEach((r) => {
        ruleByItemId[r.menu_item_id] = r.rule_type;
      });
    }
    const ruleFilter = this._adminState.diseaseRuleFilter || "mapped";

    const filtered = this._adminState.items.filter((i) => {
      if (catFilter && i.category_id !== catFilter) return false;
      if (selectedDisease) {
        const currentRule = ruleByItemId[i.id] || "neutral";
        if (ruleFilter === "mapped" && currentRule === "neutral") return false;
        if (ruleFilter === "recommended" && currentRule !== "recommended") return false;
        if (ruleFilter === "restricted" && currentRule !== "restricted") return false;
      }
      if (!q) return true;
      return `${i.name} ${i.code} ${i.category_name || ""} ${i.description || ""}`.toLowerCase().includes(q);
    });

    const summaryEl = document.getElementById("admin-menu-showing-summary");
    if (summaryEl) {
      const totalDishes = this._adminState.totalDishes ?? this._adminState.items.length;
      const filterCats = this._adminState.filterCategories || [];
      if (!catFilter && !q && !selectedDisease) {
        summaryEl.textContent = `${filterCats.length} sections · ${totalDishes} dishes total`;
      } else {
        const selectedCat = catFilter ? filterCats.find((c) => c.id === catFilter) : null;
        const prefix = selectedCat ? `${selectedCat.name}: ` : "";
        summaryEl.textContent = `${prefix}Showing ${filtered.length} of ${totalDishes} dishes`;
      }
    }

    if (filtered.length === 0) {
      wrap.innerHTML = `
        <div style="padding:36px 20px; text-align:center; color:var(--text-muted);">
          <p style="font-size:13px; margin-bottom:10px;">
            ${selectedDisease && ruleFilter === "mapped"
              ? `No dishes are mapped to "${this.escapeHtml(selectedDisease.name)}" yet.`
              : "No menu dishes match your filter."}
          </p>
          ${selectedDisease && ruleFilter === "mapped" ? `
            <button type="button" class="btn btn-primary btn-sm" onclick="App.showDiseaseMenuRulesModal('${selectedDisease.id}')">Map Dishes for ${this.escapeHtml(selectedDisease.name)}</button>
          ` : ""}
        </div>
      `;
      return;
    }

    const isAdmin = this.isAdmin();
    const userRole = String(this.currentUser?.role || "").toLowerCase();
    const canToggleStock = isAdmin || userRole === "chef";

    wrap.innerHTML = `
      <div class="table-responsive">
        <table class="data-table">
          <thead>
            <tr>
              <th>Code</th>
              <th>Dish &amp; Details</th>
              <th>Category</th>
              <th>Station</th>
              <th>Type</th>
              <th>Price</th>
              <th>GST</th>
              <th>Stock</th>
              ${isAdmin ? `<th>Actions</th>` : ""}
            </tr>
          </thead>
          <tbody>
            ${filtered.map((i) => {
              return `
                <tr>
                  <td><b>${this.escapeHtml(i.code)}</b></td>
                  <td>
                    <div style="font-weight:600; color:var(--primary);">${this.escapeHtml(i.name)}</div>
                    ${i.description ? `<div style="font-size:11px; color:var(--text-muted); margin-top:2px;">${this.escapeHtml(i.description)}</div>` : ""}
                    ${Array.isArray(i.variants) && i.variants.length > 0 ? `<div style="font-size:11px; color:#475569; margin-top:3px;">Variants: ${i.variants.map((v) => `${this.escapeHtml(v.variant_name)} ${this.formatPaise(v.price_paise)}`).join(" · ")}</div>` : ""}
                  </td>
                  <td>${this.escapeHtml(i.category_name || "-")}</td>
                  <td><span class="badge badge-info">${this.escapeHtml(i.kitchen_station_name || "-")}</span></td>
                  <td><span class="badge ${i.is_veg ? 'badge-success' : 'badge-danger'}">${i.is_veg ? 'VEG' : 'NON-VEG'}</span></td>
                  <td><b>${this.formatPaise(i.base_price_paise)}</b></td>
                  <td>${i.tax_rate_percent}%</td>
                  <td>
                    ${canToggleStock ? `
                      <button type="button" class="btn ${i.is_available ? 'btn-outline' : 'btn-primary'} btn-sm" onclick="App.toggleItem('${i.id}', ${!i.is_available})">
                        ${i.is_available ? 'Available' : 'Not Available'}
                      </button>
                    ` : `
                      <span class="badge ${i.is_available ? 'badge-success' : 'badge-neutral'}">${i.is_available ? 'Available' : 'Not Available'}</span>
                    `}
                  </td>
                  ${isAdmin ? `
                    <td>
                      <div style="display:flex; gap:6px;">
                        <button type="button" class="btn btn-outline btn-sm" onclick="App.showMenuItemModal('${i.id}')">Edit</button>
                        <button type="button" class="btn btn-danger-outline btn-sm" onclick="App.deleteMenuItem('${i.id}', '${this.escapeHtml(i.name).replace(/'/g, "\\'")}')">Delete</button>
                      </div>
                    </td>
                  ` : ""}
                </tr>
              `;
            }).join("")}
          </tbody>
        </table>
      </div>
    `;
  },

  async quickSetDiseaseRule(diseaseId, menuItemId, newRuleType) {
    if (!this._adminState) return;
    const disease = this._adminState.diseases.find((d) => d.id === diseaseId);
    if (!disease) return;

    const rules = (disease.menu_rules || [])
      .filter((r) => r.menu_item_id !== menuItemId)
      .map((r) => ({ menu_item_id: r.menu_item_id, rule_type: r.rule_type, notes: r.notes || null }));

    if (newRuleType === "recommended" || newRuleType === "restricted") {
      rules.push({ menu_item_id: menuItemId, rule_type: newRuleType });
    }

    try {
      await ApiClient.updateDiseaseMenuRules(diseaseId, rules);
      this.showToast("Updated menu rule", "success");
      this.renderMenuCatalogWorkspace({ silent: true });
    } catch (err) {
      this.showToast(err.message || "Failed to update menu rule", "danger");
    }
  },

  showDiseaseModal(diseaseId = null) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    const existing = diseaseId && this._adminState
      ? this._adminState.diseases.find((d) => d.id === diseaseId)
      : null;

    modal.style.display = "flex";
    container.innerHTML = `
      <div class="modal-header">
        <b>${existing ? `Edit Disease: ${this.escapeHtml(existing.name)}` : "Add New Disease / Dietary Profile"}</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="disease-form">
        <div class="modal-body">
          <div class="auth-grid-2">
            <div class="form-group">
              <label class="form-label" for="dis-name">Disease / Condition Name</label>
              <input type="text" id="dis-name" class="form-control" required placeholder="e.g. Celiac / Gluten Allergy" value="${existing ? this.escapeHtml(existing.name) : ""}" />
            </div>
            <div class="form-group">
              <label class="form-label" for="dis-severity">Severity Level</label>
              <select id="dis-severity" class="form-control">
                ${["mild", "moderate", "high", "critical"].map((lvl) => `
                  <option value="${lvl}" ${(existing?.severity_level || "moderate") === lvl ? "selected" : ""}>
                    ${lvl.charAt(0).toUpperCase() + lvl.slice(1)}
                  </option>
                `).join("")}
              </select>
            </div>
          </div>

          <div class="form-group">
            <label class="form-label" for="dis-avoid">Ingredients / Nutrients to Avoid (comma-separated)</label>
            <input type="text" id="dis-avoid" class="form-control" placeholder="e.g. Wheat, Maida, Barley, Soy Sauce" value="${existing ? this.escapeHtml(existing.avoid_ingredients || "") : ""}" />
          </div>

          <div class="form-group">
            <label class="form-label" for="dis-desc">Clinical / Kitchen Description</label>
            <textarea id="dis-desc" class="form-control" rows="2" placeholder="Explain dietary impact or allergen risks">${existing ? this.escapeHtml(existing.description || "") : ""}</textarea>
          </div>

          <div class="form-group">
            <label class="form-label" for="dis-rec">Recommended Preparation Notes</label>
            <textarea id="dis-rec" class="form-control" rows="2" placeholder="e.g. Use gluten-free flour or grilled protein options">${existing ? this.escapeHtml(existing.recommended_notes || "") : ""}</textarea>
          </div>

          <label class="checkbox-inline" style="margin-bottom:${!existing && this._adminState?.items?.length ? '14px' : '0'};">
            <input type="checkbox" id="dis-active" ${!existing || existing.is_active ? "checked" : ""} />
            <span>Active disease profile</span>
          </label>

          ${!existing && this._adminState?.items?.length ? `
            <div class="form-group" style="margin-top:12px; margin-bottom:0;">
              <label class="form-label">Map Menu Dishes &amp; Prices (Optional)</label>
              <div class="rule-map-list" style="max-height:200px;">
                ${this._adminState.items.map((item) => `
                  <div class="rule-map-row">
                    <div>
                      <div class="rule-map-item-title">${this.escapeHtml(item.name)} <span style="color:var(--text-muted); font-weight:500;">(${this.escapeHtml(item.code)})</span></div>
                      <div class="rule-map-item-sub">${this.escapeHtml(item.category_name || "-")} · ${this.formatPaise(item.base_price_paise)} · ${item.is_veg ? "VEG" : "NON-VEG"}</div>
                    </div>
                    <select class="form-control new-dis-rule-select" data-item-id="${this.escapeHtml(item.id)}" style="padding:6px 10px; font-size:12px;">
                      <option value="neutral">Neutral</option>
                      <option value="recommended">✓ Recommended</option>
                      <option value="restricted">✕ Restricted</option>
                    </select>
                  </div>
                `).join("")}
              </div>
            </div>
          ` : ""}
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">${existing ? "Save Changes" : "Add Disease"}</button>
        </div>
      </form>
    `;

    document.getElementById("disease-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        name: document.getElementById("dis-name").value.trim(),
        severity_level: document.getElementById("dis-severity").value,
        avoid_ingredients: document.getElementById("dis-avoid").value.trim() || null,
        description: document.getElementById("dis-desc").value.trim() || null,
        recommended_notes: document.getElementById("dis-rec").value.trim() || null,
        is_active: document.getElementById("dis-active").checked
      };

      if (!existing) {
        const menuRules = [];
        document.querySelectorAll(".new-dis-rule-select").forEach((sel) => {
          if (sel.value === "recommended" || sel.value === "restricted") {
            menuRules.push({ menu_item_id: sel.dataset.itemId, rule_type: sel.value });
          }
        });
        payload.menu_rules = menuRules;
      }

      try {
        if (existing) {
          await ApiClient.updateDisease(existing.id, payload);
          this.showToast(`Updated disease '${payload.name}'`, "success");
        } else {
          const created = await ApiClient.createDisease(payload);
          if (this._adminState) {
            this._adminState.selectedDiseaseId = created.id;
          }
          this.showToast(`Added disease '${payload.name}'`, "success");
        }
        this.closeModal();
        this.renderMenuCatalogWorkspace({ silent: true });
      } catch (err) {
        this.showToast(err.message || "Failed to save disease", "danger");
      }
    });
  },

  showDiseaseMenuRulesModal(diseaseId) {
    if (!this._adminState) return;
    const disease = this._adminState.diseases.find((d) => d.id === diseaseId);
    if (!disease) return;

    const existingMap = {};
    (disease.menu_rules || []).forEach((r) => {
      existingMap[r.menu_item_id] = r.rule_type;
    });

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";

    container.innerHTML = `
      <div class="modal-header">
        <b>Map Menu Dishes for ${this.escapeHtml(disease.name)}</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="disease-rules-form">
        <div class="modal-body">
          <div class="form-group" style="margin-bottom:12px;">
            <input type="text" id="rule-map-search" class="form-control" placeholder="Filter menu dishes..." />
          </div>
          <div class="rule-map-list" id="rule-map-list">
            ${this._adminState.items.map((item) => {
              const current = existingMap[item.id] || "neutral";
              return `
                <div class="rule-map-row" data-search="${this.escapeHtml(`${item.name} ${item.code} ${item.category_name || ""}`).toLowerCase()}">
                  <div>
                    <div class="rule-map-item-title">${this.escapeHtml(item.name)} <span style="color:var(--text-muted); font-weight:500;">(${this.escapeHtml(item.code)})</span></div>
                    <div class="rule-map-item-sub">${this.escapeHtml(item.category_name || "-")} · ${this.formatPaise(item.base_price_paise)}</div>
                  </div>
                  <select class="form-control rule-type-select" data-item-id="${this.escapeHtml(item.id)}" style="padding:6px 10px; font-size:12px;">
                    <option value="neutral" ${current === "neutral" ? "selected" : ""}>Neutral (Standard)</option>
                    <option value="recommended" ${current === "recommended" ? "selected" : ""}>✓ Recommended</option>
                    <option value="restricted" ${current === "restricted" ? "selected" : ""}>✕ Restricted / Avoid</option>
                  </select>
                </div>
              `;
            }).join("")}
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">Save Menu Rules</button>
        </div>
      </form>
    `;

    document.getElementById("rule-map-search").addEventListener("input", (e) => {
      const q = e.target.value.trim().toLowerCase();
      document.querySelectorAll("#rule-map-list .rule-map-row").forEach((row) => {
        const match = !q || (row.dataset.search || "").includes(q);
        row.style.display = match ? "grid" : "none";
      });
    });

    document.getElementById("disease-rules-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const rules = [];
      document.querySelectorAll("#rule-map-list .rule-type-select").forEach((sel) => {
        if (sel.value === "recommended" || sel.value === "restricted") {
          rules.push({
            menu_item_id: sel.dataset.itemId,
            rule_type: sel.value
          });
        }
      });

      try {
        await ApiClient.updateDiseaseMenuRules(disease.id, rules);
        this.closeModal();
        this.showToast(`Updated menu rules for '${disease.name}'`, "success");
        this._adminState.selectedDiseaseId = disease.id;
        this.renderMenuCatalogWorkspace({ silent: true });
      } catch (err) {
        this.showToast(err.message || "Failed to save menu rules", "danger");
      }
    });
  },

  async deleteDisease(diseaseId, diseaseName) {
    if (!confirm(`Delete disease profile "${diseaseName}" and its menu mappings?`)) return;
    try {
      await ApiClient.deleteDisease(diseaseId);
      this.showToast(`Deleted '${diseaseName}'`, "success");
      this.renderMenuCatalogWorkspace({ silent: true });
    } catch (err) {
      this.showToast(err.message || "Failed to delete disease", "danger");
    }
  },

  showMenuItemModal(itemId = null) {
    if (!this._adminState) return;
    const { categories, stations, items } = this._adminState;
    if (categories.length === 0 || stations.length === 0) {
      this.showToast("Please ensure at least one food category and kitchen station exist first.", "warning");
      return;
    }

    const existing = itemId ? items.find((i) => i.id === itemId) : null;
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";

    container.innerHTML = `
      <div class="modal-header">
        <b>${existing ? `Edit Dish: ${this.escapeHtml(existing.name)}` : "Add New Menu Item"}</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="menu-item-form">
        <div class="modal-body">
          <div class="auth-grid-2">
            <div class="form-group">
              <label class="form-label" for="mi-name">Dish Name</label>
              <input type="text" id="mi-name" class="form-control" required placeholder="e.g. Grilled Tofu Salad" value="${existing ? this.escapeHtml(existing.name) : ""}" />
            </div>
            <div class="form-group">
              <label class="form-label" for="mi-code">Item Code</label>
              <input type="text" id="mi-code" class="form-control" required placeholder="e.g. SAL-01" value="${existing ? this.escapeHtml(existing.code) : ""}" />
            </div>
          </div>

          <div class="auth-grid-2">
            <div class="form-group">
              <label class="form-label" for="mi-category">Food Category</label>
              <select id="mi-category" class="form-control" required>
                ${categories.map((c) => `
                  <option value="${this.escapeHtml(c.id)}" ${existing?.category_id === c.id ? "selected" : ""}>
                    ${this.escapeHtml(c.name)}
                  </option>
                `).join("")}
              </select>
            </div>
            <div class="form-group">
              <label class="form-label" for="mi-station">Kitchen Station</label>
              <select id="mi-station" class="form-control" required>
                ${stations.map((s) => `
                  <option value="${this.escapeHtml(s.id)}" ${existing?.kitchen_station_id === s.id ? "selected" : ""}>
                    ${this.escapeHtml(s.name)}
                  </option>
                `).join("")}
              </select>
            </div>
          </div>

          <div class="auth-grid-2">
            <div class="form-group">
              <label class="form-label" for="mi-price">Price (₹)</label>
              <input type="number" id="mi-price" class="form-control" required min="0" step="0.01" value="${existing ? (existing.base_price_paise / 100).toFixed(2) : "250.00"}" />
            </div>
            <div class="form-group">
              <label class="form-label" for="mi-gst">GST Rate (%)</label>
              <input type="number" id="mi-gst" class="form-control" required min="0" max="28" step="0.5" value="${existing ? existing.tax_rate_percent : "5"}" />
            </div>
          </div>

          <div class="form-group">
            <label class="form-label" for="mi-desc">Description &amp; Ingredients</label>
            <textarea id="mi-desc" class="form-control" rows="2" placeholder="Optional dish description or key ingredients">${existing ? this.escapeHtml(existing.description || "") : ""}</textarea>
          </div>

          <div style="display:flex; gap:20px; flex-wrap:wrap;">
            <label class="checkbox-inline">
              <input type="checkbox" id="mi-veg" ${!existing || existing.is_veg ? "checked" : ""} />
              <span>Vegetarian Dish</span>
            </label>
            <label class="checkbox-inline">
              <input type="checkbox" id="mi-available" ${!existing || existing.is_available ? "checked" : ""} />
              <span>Available (In Stock)</span>
            </label>
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">${existing ? "Save Menu Item" : "Create Menu Item"}</button>
        </div>
      </form>
    `;

    document.getElementById("menu-item-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const priceRupees = parseFloat(document.getElementById("mi-price").value || "0");
      const gstPercent = parseFloat(document.getElementById("mi-gst").value || "5");
      const payload = {
        name: document.getElementById("mi-name").value.trim(),
        code: document.getElementById("mi-code").value.trim().toUpperCase(),
        category_id: document.getElementById("mi-category").value,
        kitchen_station_id: document.getElementById("mi-station").value,
        base_price_paise: Math.max(0, Math.round(priceRupees * 100)),
        tax_rate_percent: Math.max(0, gstPercent),
        description: document.getElementById("mi-desc").value.trim() || null,
        is_veg: document.getElementById("mi-veg").checked,
        is_available: document.getElementById("mi-available").checked
      };

      try {
        if (existing) {
          await ApiClient.updateMenuItem(existing.id, payload);
          this.showToast(`Updated '${payload.name}'`, "success");
        } else {
          await ApiClient.createMenuItem(payload);
          this.showToast(`Added '${payload.name}' to menu`, "success");
        }
        this.closeModal();
        await this.renderMenuCatalogWorkspace({ silent: true });
      } catch (err) {
        this.showToast(err.message || "Failed to save menu item", "danger");
      }
    });
  },

  async deleteMenuItem(itemId, itemName) {
    if (!confirm(`Delete menu item "${itemName}"?`)) return;
    try {
      await ApiClient.deleteMenuItem(itemId);
      this.showToast(`Deleted '${itemName}'`, "success");
      await this.renderMenuCatalogWorkspace({ silent: true });
    } catch (err) {
      this.showToast(err.message || "Failed to delete menu item", "danger");
    }
  },

  showImportMenuPdfModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can import menu PDFs.", "warning");
      return;
    }
    const stations = this._adminState?.stations || [];
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.style.maxWidth = "";
    container.style.width = "";

    container.innerHTML = `
      <div class="modal-header">
        <b>Import Food Menu from PDF</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="import-menu-pdf-form">
        <div class="modal-body">
          <p style="margin-top:0; font-size:13px; color:var(--text-muted); line-height:1.5;">
            Upload a restaurant menu PDF. Valid categories, dishes, descriptions, prices, variants, and stations will be saved directly to your Menu Catalog. Any items with missing prices or uncertain categories can be reviewed separately.
          </p>
          <div class="form-group">
            <label class="form-label" for="menu-pdf-file">Menu PDF File *</label>
            <input type="file" id="menu-pdf-file" class="form-control" accept=".pdf,application/pdf" required />
          </div>
          <div class="auth-grid-2">
            <div class="form-group">
              <label class="form-label" for="menu-pdf-gst">Default GST %</label>
              <input type="number" id="menu-pdf-gst" class="form-control" value="5" min="0" max="28" step="0.5" />
            </div>
            <div class="form-group">
              <label class="form-label" for="menu-pdf-station">Kitchen Station</label>
              <select id="menu-pdf-station" class="form-control">
                <option value="">Auto-detect by category/dish</option>
                ${stations.map((s) => `<option value="${this.escapeHtml(s.id)}">${this.escapeHtml(s.name)}</option>`).join("")}
              </select>
            </div>
          </div>
          <div id="menu-pdf-progress-wrap" style="display:none; margin-top:12px; padding:10px 12px; background:#F8FAFC; border:1px solid var(--border-color); border-radius:8px;">
            <div style="display:flex; justify-content:space-between; font-size:12px; color:var(--primary); font-weight:600; margin-bottom:6px;">
              <span id="menu-pdf-progress-label">Uploading &amp; validating PDF...</span>
              <span id="menu-pdf-progress-pct">5%</span>
            </div>
            <div style="height:7px; background:#E2E8F0; border-radius:999px; overflow:hidden; margin-bottom:8px;">
              <div id="menu-pdf-progress-bar" style="height:100%; width:5%; background:var(--primary, #1e3a8a); border-radius:999px; transition:width 0.2s ease;"></div>
            </div>
            <div id="menu-pdf-progress-meta" style="display:grid; grid-template-columns:repeat(auto-fit, minmax(120px, 1fr)); gap:6px; font-size:11px; color:var(--text-muted);">
              <span>Pages: <b id="menu-pdf-prog-pages">0 / 0</b></span>
              <span>Active: <b id="menu-pdf-prog-active">-</b></span>
              <span>Digital / OCR: <b id="menu-pdf-prog-mode">0 / 0</b></span>
              <span>Failed: <b id="menu-pdf-prog-failed">0</b></span>
              <span>Items found: <b id="menu-pdf-prog-items">0</b></span>
            </div>
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" id="import-menu-pdf-btn" class="btn btn-primary">Upload &amp; Import Menu</button>
        </div>
      </form>
    `;

    document.getElementById("import-menu-pdf-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const fileInput = document.getElementById("menu-pdf-file");
      const file = fileInput?.files?.[0];
      if (!file) {
        this.showToast("Please select a PDF file.", "warning");
        return;
      }
      const btn = document.getElementById("import-menu-pdf-btn");
      const progWrap = document.getElementById("menu-pdf-progress-wrap");
      btn.disabled = true;
      btn.textContent = "Importing...";
      progWrap.style.display = "block";
      this._updatePdfProgressUi({ current_stage: "Uploading & validating PDF", completed_pages: 0, total_pages: 1 });

      try {
        const stationId = document.getElementById("menu-pdf-station").value || null;
        const gstRate = Number(document.getElementById("menu-pdf-gst").value || 5);
        const initialJob = await ApiClient.uploadMenuImportPdf(file, {
          kitchen_station_id: stationId,
          tax_rate_percent: gstRate,
          auto_import: true
        });

        await this._pollMenuImportUntilDone(initialJob, { taxRate: gstRate, stationId, autoImport: true });
      } catch (err) {
        progWrap.style.display = "none";
        this.showToast(err.message || "Failed to import menu PDF.", "danger");
        btn.disabled = false;
        btn.textContent = "Upload & Import Menu";
      }
    });
  },

  _updatePdfProgressUi(jobSnap) {
    const labelEl = document.getElementById("menu-pdf-progress-label");
    const pctEl = document.getElementById("menu-pdf-progress-pct");
    const barEl = document.getElementById("menu-pdf-progress-bar");
    if (!labelEl || !pctEl || !barEl) return;

    const total = Math.max(1, jobSnap.total_pages || 1);
    const completed = Math.max(0, jobSnap.completed_pages ?? jobSnap.processed_pages ?? 0);
    const isDone = jobSnap.processing_status && !["pending", "processing"].includes(jobSnap.processing_status);
    const pct = isDone ? 100 : Math.max(6, Math.min(95, Math.round((completed / total) * 90)));

    labelEl.textContent = jobSnap.current_stage || `Processing pages (${completed} / ${total})...`;
    pctEl.textContent = `${pct}%`;
    barEl.style.width = `${pct}%`;

    const setTxt = (id, val) => {
      const el = document.getElementById(id);
      if (el) el.textContent = val;
    };
    setTxt("menu-pdf-prog-pages", `${completed} / ${jobSnap.total_pages || 0}`);
    const active = Array.isArray(jobSnap.processing_pages) && jobSnap.processing_pages.length > 0
      ? `p.${jobSnap.processing_pages.slice(0, 6).join(", p.")}${jobSnap.processing_pages.length > 6 ? "..." : ""}`
      : (isDone ? "Done" : "-");
    setTxt("menu-pdf-prog-active", active);
    setTxt("menu-pdf-prog-mode", `${jobSnap.digital_pages ?? 0} / ${jobSnap.ocr_pages ?? 0}`);
    setTxt("menu-pdf-prog-failed", String(jobSnap.failed_pages ?? 0));
    setTxt("menu-pdf-prog-items", String(jobSnap.items_extracted_so_far ?? 0));
  },

  async _pollMenuImportUntilDone(initialJob, previewOptions = {}) {
    let currentJob = initialJob;
    this._updatePdfProgressUi(currentJob);
    while (currentJob.processing_status === "pending" || currentJob.processing_status === "processing") {
      await new Promise((r) => setTimeout(r, 220));
      currentJob = await ApiClient.getMenuImportJob(currentJob.id);
      this._updatePdfProgressUi(currentJob);
    }

    if (currentJob.processing_status === "failed") {
      throw new Error(currentJob.error_message || "Failed to extract menu from PDF.");
    }

    if (previewOptions.autoImport) {
      const hasIssues = (currentJob.unresolved_items_count || 0) > 0 || (currentJob.failed_pages || 0) > 0;
      this._lastUnresolvedImportJob = hasIssues ? currentJob : null;
      this._updatePdfProgressUi({ ...currentJob, current_stage: "Refreshing Menu Catalog..." });
      await this.renderMenuCatalogWorkspace({ silent: true });
      this.renderDirectImportResultModal(currentJob, previewOptions);
      return;
    }

    this._updatePdfProgressUi({ ...currentJob, current_stage: "Loading editable preview..." });
    await this.renderMenuImportPreviewModal(currentJob.id, previewOptions);
  },

  openLastUnresolvedImport() {
    const job = this._lastUnresolvedImportJob;
    if (!job) return;
    this.renderMenuImportPreviewModal(job.id, {
      taxRate: job.tax_rate_percent,
      stationId: job.kitchen_station_id,
      reviewFilter: "unresolved"
    });
  },

  async retryFailedMenuImportPages(jobId, options = {}) {
    try {
      const st = this._importPreviewState || {};
      const failedOnly = options.failedOnly !== undefined ? Boolean(options.failedOnly) : true;
      const autoImport = Boolean(options.autoImport ?? (this._lastUnresolvedImportJob?.id === jobId));
      const container = document.getElementById("modal-container");
      if (container) {
        const title = failedOnly ? "Retrying Failed Pages" : "Re-running Menu Extraction with Gemini AI";
        const subtitle = failedOnly
          ? "Retrying failed pages while keeping completed pages..."
          : "Re-analyzing all pages with Gemini AI Vision...";
        container.innerHTML = `
          <div class="modal-header">
            <b>${title}</b>
            <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
          </div>
          <div class="modal-body">
            <div id="menu-pdf-progress-wrap" style="padding:12px; background:#F8FAFC; border:1px solid var(--border-color); border-radius:8px;">
              <div style="display:flex; justify-content:space-between; font-size:12px; color:var(--primary); font-weight:600; margin-bottom:6px;">
                <span id="menu-pdf-progress-label">${subtitle}</span>
                <span id="menu-pdf-progress-pct">10%</span>
              </div>
              <div style="height:7px; background:#E2E8F0; border-radius:999px; overflow:hidden; margin-bottom:8px;">
                <div id="menu-pdf-progress-bar" style="height:100%; width:10%; background:var(--primary, #1e3a8a); border-radius:999px; transition:width 0.2s ease;"></div>
              </div>
              <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(120px, 1fr)); gap:6px; font-size:11px; color:var(--text-muted);">
                <span>Pages: <b id="menu-pdf-prog-pages">-</b></span>
                <span>Active: <b id="menu-pdf-prog-active">-</b></span>
                <span>Digital / OCR: <b id="menu-pdf-prog-mode">0 / 0</b></span>
                <span>Failed: <b id="menu-pdf-prog-failed">0</b></span>
                <span>Items found: <b id="menu-pdf-prog-items">0</b></span>
              </div>
            </div>
          </div>
        `;
      }
      const retriedJob = await ApiClient.retryMenuImportJob(jobId, failedOnly, autoImport);
      await this._pollMenuImportUntilDone(retriedJob, {
        taxRate: options.taxRate ?? st.taxRate,
        stationId: options.stationId ?? st.stationId,
        autoImport
      });
    } catch (err) {
      this.showToast(err.message || "Failed to retry failed pages.", "danger");
      await this.renderMenuImportPreviewModal(jobId);
    }
  },

  renderDirectImportResultModal(job, options = {}) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.style.maxWidth = "660px";
    container.style.width = "92%";

    const totalPages = job.total_pages ?? 0;
    const processedPages = job.completed_pages ?? job.processed_pages ?? 0;
    const ocrPages = job.ocr_pages ?? 0;
    const failedPages = job.failed_pages ?? 0;
    const extracted = job.items_extracted_so_far ?? 0;
    const saved = job.saved_items_count ?? 0;
    const categoriesCreated = job.categories_created_count ?? 0;
    const dupSkipped = job.duplicate_skipped_count ?? 0;
    const missingPrice = job.missing_price_count ?? 0;
    const needsCat = job.needs_category_count ?? 0;
    const possibleDup = job.possible_duplicate_count ?? 0;
    const unresolved = job.unresolved_items_count ?? 0;

    let bannerBg = "#DCFCE7";
    let bannerColor = "#166534";
    let bannerMsg = `Imported ${saved} dish(es) and ${categoriesCreated} new categor(y/ies) directly into Menu Catalog.`;
    if (failedPages > 0 || job.processing_status === "partially_completed") {
      bannerBg = "#FEF3C7";
      bannerColor = "#92400E";
      bannerMsg = `Partially completed: ${saved} dish(es) saved, but ${failedPages} page(s) failed extraction.`;
    } else if (unresolved > 0) {
      bannerBg = "#FEF3C7";
      bannerColor = "#92400E";
      bannerMsg = `Saved ${saved} valid dish(es) directly into Menu Catalog. ${unresolved} unresolved entry/entries require review.`;
    } else if (saved === 0 && possibleDup > 0) {
      bannerBg = "#EFF6FF";
      bannerColor = "#1E40AF";
      bannerMsg = `All ${extracted} extracted dish(es) already exist in your Menu Catalog or were flagged as duplicate candidates.`;
    }

    const safeTax = Number(options.taxRate ?? job.tax_rate_percent ?? 5);
    const safeStation = options.stationId ?? job.kitchen_station_id ?? "";
    const engine = job.parser_engine || "hybrid_local";
    const usedGemini = engine === "gemini";
    const fallbackReason = job.fallback_reason || "";

    container.innerHTML = `
      <div class="modal-header">
        <div>
          <b>PDF Menu Import Summary &mdash; ${this.escapeHtml(job.uploaded_file_name || "Menu PDF")}</b>
          <div style="margin-top:4px; font-size:11px;">
            <span class="badge ${usedGemini ? "badge-success" : "badge-warning"}">${usedGemini ? "Parsed with Gemini AI Vision" : "Local OCR Fallback (AI Not Used)"}</span>
          </div>
        </div>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <div class="modal-body">
        <div style="padding:12px 14px; background:${bannerBg}; color:${bannerColor}; border-radius:8px; font-size:13px; margin-bottom:14px;">
          <b>${this.escapeHtml(bannerMsg)}</b>
          ${failedPages > 0 && job.error_message ? `<div style="margin-top:4px; font-size:12px;">${this.escapeHtml(job.error_message)}</div>` : ""}
        </div>
        ${!usedGemini ? `
          <div style="margin-bottom:12px; padding:10px 12px; background:#FFFBEB; border:1px solid #FCD34D; color:#92400E; border-radius:8px; font-size:12px; display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
            <div>
              <b>Gemini AI Vision did not process this PDF:</b> ${this.escapeHtml(fallbackReason || "An older local daemon was running or Gemini was unreachable, so local Tesseract OCR ran instead.")}
            </div>
            <button type="button" class="btn btn-outline btn-sm" style="background:#fff;" onclick="App.retryFailedMenuImportPages('${this.escapeHtml(job.id)}', { failedOnly: false, autoImport: true, taxRate: ${safeTax}, stationId: '${this.escapeHtml(safeStation)}' })">
              Re-run with Gemini AI
            </button>
          </div>
        ` : ""}
        <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px; font-size:13px;">
          <div style="padding:10px 12px; border:1px solid var(--border-color); border-radius:8px;">
            <div style="font-weight:700; color:var(--primary); margin-bottom:6px;">Extraction &amp; Pages</div>
            <div>Parser engine: <b>${usedGemini ? "Gemini AI Vision" : "Local OCR Fallback"}</b></div>
            <div>PDF pages processed: <b>${processedPages} / ${totalPages}</b></div>
            <div>Pages via Image/OCR: <b>${ocrPages}</b></div>
            <div>Failed pages: <b>${failedPages}</b></div>
            <div>Total food items extracted: <b>${extracted}</b></div>
          </div>
          <div style="padding:10px 12px; border:1px solid var(--border-color); border-radius:8px;">
            <div style="font-weight:700; color:var(--primary); margin-bottom:6px;">Menu Catalog &amp; Review</div>
            <div>Successfully saved: <b>${saved}</b> (${categoriesCreated} new categor(y/ies))</div>
            <div>Items with missing prices: <b>${missingPrice}</b></div>
            <div>Items needing category correction: <b>${needsCat}</b></div>
            <div>Possible duplicates: <b>${possibleDup}</b>${dupSkipped > 0 ? ` (${dupSkipped} skipped)` : ""}</div>
          </div>
        </div>
      </div>
      <div class="modal-footer" style="justify-content:space-between; flex-wrap:wrap; gap:8px;">
        <div style="display:flex; gap:8px; flex-wrap:wrap;">
          ${failedPages > 0 ? `
            <button type="button" class="btn btn-outline" onclick="App.retryFailedMenuImportPages('${this.escapeHtml(job.id)}', { autoImport: true, taxRate: ${safeTax}, stationId: '${this.escapeHtml(safeStation)}' })">
              Retry Failed Page(s)
            </button>
          ` : ""}
          ${unresolved > 0 ? `
            <button type="button" class="btn btn-outline" onclick="App.renderMenuImportPreviewModal('${this.escapeHtml(job.id)}', { taxRate: ${safeTax}, stationId: '${this.escapeHtml(safeStation)}', reviewFilter: 'unresolved' })">
              Review Unresolved Items (${unresolved})
            </button>
          ` : ""}
        </div>
        <button type="button" class="btn btn-primary" onclick="App.closeModal()">Done &mdash; View Menu Catalog</button>
      </div>
    `;
  },

  _getImportFlagBadgesHtml(item, cat) {
    const flags = Array.isArray(item.validation_flags) ? item.validation_flags : [];
    const badges = [];
    if (cat?.is_unclassified || flags.includes("unclassified_category")) {
      badges.push(`<span class="badge badge-warning">Unclassified</span>`);
    } else if (flags.includes("uncertain_category")) {
      badges.push(`<span class="badge badge-warning">Uncertain Category</span>`);
    }
    if (item.price_paise === null || item.price_paise === undefined || flags.includes("missing_price")) {
      badges.push(`<span class="badge badge-danger">Missing Price</span>`);
    }
    if (flags.includes("existing_catalog_match") || item.duplicate_of_item_id) {
      badges.push(`<span class="badge badge-info">Already in Catalog</span>`);
    } else if (flags.includes("possible_duplicate") || item.duplicate_group_id) {
      badges.push(`<span class="badge badge-warning">Possible Duplicate</span>`);
    }
    if (item.source_page) {
      badges.push(`<span class="badge badge-neutral">p.${item.source_page}</span>`);
    }
    return badges.join(" ");
  },

  async renderMenuImportPreviewModal(jobId, options = {}) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.style.maxWidth = "1160px";
    container.style.width = "96%";
    container.innerHTML = `<div style="padding:36px; text-align:center;">Loading menu import preview...</div>`;

    try {
      const [preview, stations] = await Promise.all([
        ApiClient.getMenuImportPreview(jobId),
        this._adminState?.stations?.length ? Promise.resolve(this._adminState.stations) : ApiClient.getKitchenStations()
      ]);

      const prevState = this._importPreviewState?.jobId === jobId ? this._importPreviewState : {};
      this._importPreviewState = {
        jobId,
        preview,
        stations,
        taxRate: options.taxRate ?? preview.job?.tax_rate_percent ?? 5,
        stationId: options.stationId ?? preview.job?.kitchen_station_id ?? "",
        showPdf: Boolean(prevState.showPdf),
        categoryFilter: prevState.categoryFilter || "",
        reviewFilter: options.reviewFilter ?? prevState.reviewFilter ?? "all"
      };
      this.paintMenuImportPreviewModal();
    } catch (err) {
      container.innerHTML = `
        <div class="modal-header">
          <b>Menu Import Preview</b>
          <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <div class="modal-body" style="color:var(--danger);">${this.escapeHtml(err.message || "Failed to load preview.")}</div>
        <div class="modal-footer"><button type="button" class="btn btn-outline" onclick="App.closeModal()">Close</button></div>
      `;
    }
  },

  paintMenuImportPreviewModal() {
    const st = this._importPreviewState;
    if (!st) return;
    const { jobId, preview, stations } = st;
    const { job, summary, categories } = preview;
    const container = document.getElementById("modal-container");

    const allRows = [];
    categories.forEach((cat) => {
      (cat.items || []).forEach((item) => {
        allRows.push({ cat, item });
      });
    });

    const filteredRows = allRows.filter(({ cat, item }) => {
      if (st.categoryFilter && cat.id !== st.categoryFilter) return false;
      const flags = item.validation_flags || [];
      if (st.reviewFilter === "unresolved") {
        return item.review_status !== "approved";
      }
      if (st.reviewFilter === "review") {
        return item.review_status === "needs_review" || cat.is_unclassified || flags.length > 0;
      }
      if (st.reviewFilter === "missing_price") {
        return item.price_paise === null || item.price_paise === undefined || flags.includes("missing_price");
      }
      if (st.reviewFilter === "duplicates") {
        return Boolean(item.duplicate_group_id || item.duplicate_of_item_id || flags.includes("possible_duplicate") || flags.includes("existing_catalog_match"));
      }
      return true;
    });
    const unresolvedCount = allRows.filter(({ item }) => item.review_status !== "approved").length;

    const validSelected = allRows.filter(({ cat, item }) => (
      item.is_selected && !cat.is_unclassified && item.price_paise !== null && item.price_paise !== undefined && item.review_status !== "approved"
    ));
    const blockedSelected = allRows.filter(({ cat, item }) => (
      item.is_selected && (cat.is_unclassified || item.price_paise === null || item.price_paise === undefined) && item.review_status !== "approved"
    ));

    const assignableCats = categories.filter((c) => !c.is_unclassified);
    const defaultAddCatId = (assignableCats[0] || categories[0])?.id || "";
    const previewEngine = summary.parser_engine || job.parser_engine || "hybrid_local";
    const previewUsedGemini = previewEngine === "gemini";
    const previewFallbackReason = summary.fallback_reason || job.fallback_reason || "";

    container.innerHTML = `
      <div class="modal-header">
        <div>
          <b>Review Extracted Menu &mdash; ${this.escapeHtml(job.uploaded_file_name)}</b>
          <span class="badge ${previewUsedGemini ? "badge-success" : "badge-warning"}" style="margin-left:8px;">${previewUsedGemini ? "Gemini AI Vision" : "Local OCR Fallback"}</span>
          <div style="font-size:12px; color:var(--text-muted); margin-top:2px;">
            Edit categories, dishes, descriptions, prices, stations, or food types before saving into the Menu Catalog.
          </div>
        </div>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <div class="modal-body" style="max-height:74vh; overflow-y:auto;">
        ${!previewUsedGemini ? `
          <div style="margin-bottom:12px; padding:10px 12px; background:#FFFBEB; color:#92400E; border:1px solid #FCD34D; border-radius:8px; font-size:12px; display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
            <div>
              <b>Parsed using Local OCR Fallback (Gemini AI did not run):</b> ${this.escapeHtml(previewFallbackReason || "Uploaded before AI server restart or while Gemini was temporarily unreachable.")}
            </div>
            <button type="button" class="btn btn-outline btn-sm" style="background:#fff;" onclick="App.retryFailedMenuImportPages('${this.escapeHtml(jobId)}', { failedOnly: false, autoImport: false })">
              Re-run with Gemini AI
            </button>
          </div>
        ` : ""}
        <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(150px, 1fr)); gap:10px; margin-bottom:14px;">
          <div style="padding:10px 12px; background:#F8FAFC; border:1px solid var(--border-color); border-radius:8px;">
            <div style="font-size:11px; color:var(--text-muted); text-transform:uppercase;">Pages Processed</div>
            <div style="font-weight:700; font-size:16px; color:var(--primary);">${summary.processed_pages} / ${summary.total_pages}</div>
            <div style="font-size:11px; color:var(--text-muted);">${summary.ocr_pages} OCR · ${summary.failed_pages} failed</div>
          </div>
          <div style="padding:10px 12px; background:#F8FAFC; border:1px solid var(--border-color); border-radius:8px;">
            <div style="font-size:11px; color:var(--text-muted); text-transform:uppercase;">Categories</div>
            <div style="font-weight:700; font-size:16px; color:var(--primary);">${summary.total_categories}</div>
            <div style="font-size:11px; color:var(--text-muted);">${assignableCats.length} classified</div>
          </div>
          <div style="padding:10px 12px; background:#F8FAFC; border:1px solid var(--border-color); border-radius:8px;">
            <div style="font-size:11px; color:var(--text-muted); text-transform:uppercase;">Detected Dishes</div>
            <div style="font-weight:700; font-size:16px; color:var(--primary);">${summary.total_items}</div>
            <div style="font-size:11px; color:var(--text-muted);">${summary.classified_items} classified · ${validSelected.length} ready</div>
          </div>
          <div style="padding:10px 12px; background:${summary.uncertain_items > 0 || summary.missing_price_items > 0 ? "#FFFBEB" : "#F8FAFC"}; border:1px solid ${summary.uncertain_items > 0 || summary.missing_price_items > 0 ? "#FCD34D" : "var(--border-color)"}; border-radius:8px;">
            <div style="font-size:11px; color:var(--text-muted); text-transform:uppercase;">Review &amp; Warnings</div>
            <div style="font-weight:700; font-size:14px; color:#B45309;">${summary.uncertain_items} uncertain · ${summary.missing_price_items} no price</div>
            <div style="font-size:11px; color:var(--text-muted);">${summary.unclassified_items} unclassified · ${summary.duplicate_flagged_items} duplicates</div>
          </div>
        </div>

        ${Array.isArray(summary.failed_page_errors) && summary.failed_page_errors.length > 0 ? `
          <div style="margin-bottom:12px; padding:10px 12px; background:#FEE2E2; color:#991B1B; border-radius:8px; font-size:12px; display:flex; justify-content:space-between; align-items:center; gap:10px; flex-wrap:wrap;">
            <div>
              <b>Partial import warning &mdash; ${summary.failed_pages} page(s) failed:</b> ${summary.failed_page_errors.map((e) => this.escapeHtml(e)).join(" | ")}
            </div>
            <button type="button" class="btn btn-outline btn-sm" style="background:#fff; color:#991B1B; border-color:#FCA5A5;" onclick="App.retryFailedMenuImportPages('${this.escapeHtml(jobId)}')">
              Retry Failed Page(s) Only
            </button>
          </div>
        ` : ""}

        <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center; justify-content:space-between; margin-bottom:12px; padding:10px 12px; background:#F8FAFC; border:1px solid var(--border-color); border-radius:8px;">
          <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center;">
            <select id="imp-prev-cat-filter" class="form-control" style="max-width:210px;">
              <option value="">All Detected Categories (${categories.length})</option>
              ${categories.map((c) => `
                <option value="${this.escapeHtml(c.id)}" ${st.categoryFilter === c.id ? "selected" : ""}>
                  ${this.escapeHtml(c.category_name)} (${(c.items || []).length})
                </option>
              `).join("")}
            </select>
            <select id="imp-prev-review-filter" class="form-control" style="max-width:210px;">
              <option value="all" ${st.reviewFilter === "all" ? "selected" : ""}>All Items (${allRows.length})</option>
              <option value="unresolved" ${st.reviewFilter === "unresolved" ? "selected" : ""}>Unresolved Items (${unresolvedCount})</option>
              <option value="review" ${st.reviewFilter === "review" ? "selected" : ""}>Needs Review (${summary.uncertain_items})</option>
              <option value="missing_price" ${st.reviewFilter === "missing_price" ? "selected" : ""}>Missing Price (${summary.missing_price_items})</option>
              <option value="duplicates" ${st.reviewFilter === "duplicates" ? "selected" : ""}>Duplicate Candidates (${summary.duplicate_flagged_items})</option>
            </select>
          </div>
          <div style="display:flex; flex-wrap:wrap; gap:8px; align-items:center;">
            <button type="button" id="imp-prev-toggle-pdf" class="btn btn-outline btn-sm">${st.showPdf ? "Hide Original PDF" : "View Original PDF"}</button>
            <button type="button" id="imp-prev-add-cat-btn" class="btn btn-outline btn-sm">+ Add Category</button>
            <button type="button" id="imp-prev-rename-cat-btn" class="btn btn-outline btn-sm">Rename Category</button>
            <button type="button" id="imp-prev-toggle-add-item" class="btn btn-accent btn-sm">+ Add Missing Dish</button>
          </div>
        </div>

        ${st.showPdf ? `
          <div style="margin-bottom:14px; border:1px solid var(--border-color); border-radius:8px; overflow:hidden; height:320px;">
            <iframe src="${ApiClient.getMenuImportPdfUrl(jobId)}" style="width:100%; height:100%; border:none;"></iframe>
          </div>
        ` : ""}

        <form id="imp-prev-add-item-form" style="display:none; margin-bottom:14px; padding:12px; background:#F8FAFC; border:1px solid var(--border-color); border-radius:8px;">
          <div style="font-weight:600; font-size:13px; margin-bottom:8px; color:var(--primary);">Add Missing Menu Item to Preview</div>
          <div style="display:grid; grid-template-columns:2fr 1.5fr 1fr 1fr 1fr; gap:8px; margin-bottom:8px;">
            <input type="text" id="imp-add-name" class="form-control" placeholder="Dish Name *" required />
            <select id="imp-add-cat" class="form-control" required>
              ${categories.map((c) => `<option value="${this.escapeHtml(c.id)}" ${c.id === defaultAddCatId ? "selected" : ""}>${this.escapeHtml(c.category_name)}</option>`).join("")}
            </select>
            <select id="imp-add-station" class="form-control">
              <option value="">Auto Station</option>
              ${stations.map((s) => `<option value="${this.escapeHtml(s.id)}">${this.escapeHtml(s.name)}</option>`).join("")}
            </select>
            <select id="imp-add-veg" class="form-control">
              <option value="true">Veg</option>
              <option value="false">Non-Veg</option>
            </select>
            <input type="number" id="imp-add-price" class="form-control" min="0" step="0.01" placeholder="Price" />
          </div>
          <div style="display:flex; gap:8px;">
            <input type="text" id="imp-add-desc" class="form-control" placeholder="Optional description..." />
            <button type="submit" class="btn btn-primary btn-sm">Add Dish</button>
          </div>
        </form>

        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th style="width:36px;"><input type="checkbox" id="imp-prev-select-all" ${allRows.length > 0 && allRows.every(({ item }) => item.is_selected) ? "checked" : ""} /></th>
                <th>Code</th>
                <th style="min-width:250px;">Dish &amp; Details</th>
                <th style="min-width:160px;">Category</th>
                <th style="min-width:140px;">Station</th>
                <th style="min-width:125px;">Type</th>
                <th style="min-width:105px;">Price</th>
                <th>GST</th>
                <th>Actions</th>
              </tr>
            </thead>
            <tbody>
              ${filteredRows.length === 0 ? `
                <tr><td colspan="9" style="text-align:center; padding:24px; color:var(--text-muted);">No extracted dishes match this filter.</td></tr>
              ` : filteredRows.map(({ cat, item }) => {
                const flagsHtml = this._getImportFlagBadgesHtml(item, cat);
                const rowBg = cat.is_unclassified || item.price_paise === null ? "background:#FFFDF5;" : "";
                return `
                  <tr data-imp-item-id="${this.escapeHtml(item.id)}" style="${rowBg}">
                    <td>
                      <input type="checkbox" class="imp-row-select" data-id="${this.escapeHtml(item.id)}" ${item.is_selected ? "checked" : ""} />
                    </td>
                    <td style="font-size:12px; color:var(--text-muted);">
                      <b>${this.escapeHtml(item.item_code || "AUTO")}</b>
                    </td>
                    <td>
                      <input type="text" class="form-control imp-row-name" data-id="${this.escapeHtml(item.id)}" value="${this.escapeHtml(item.item_name)}" style="font-weight:600; margin-bottom:4px; padding:5px 8px;" />
                      <input type="text" class="form-control imp-row-desc" data-id="${this.escapeHtml(item.id)}" value="${this.escapeHtml(item.description || "")}" placeholder="Description (optional)" style="font-size:12px; padding:4px 8px; margin-bottom:4px;" />
                      ${Array.isArray(item.variants) && item.variants.length > 0 ? `<div style="font-size:11px; color:#475569; margin-bottom:4px;">Variants: ${item.variants.map((v) => `${this.escapeHtml(v.variant_name)} ${Number(v.price).toFixed(2)}`).join(" · ")}</div>` : ""}
                      <div style="display:flex; flex-wrap:wrap; gap:4px;">${flagsHtml}</div>
                    </td>
                    <td>
                      <select class="form-control imp-row-cat" data-id="${this.escapeHtml(item.id)}" style="${cat.is_unclassified ? "border-color:#F59E0B; background:#FEF3C7;" : ""}">
                        ${categories.map((c) => `
                          <option value="${this.escapeHtml(c.id)}" ${c.id === item.category_id ? "selected" : ""}>
                            ${this.escapeHtml(c.category_name)}
                          </option>
                        `).join("")}
                      </select>
                    </td>
                    <td>
                      <select class="form-control imp-row-station" data-id="${this.escapeHtml(item.id)}">
                        ${stations.map((s) => `
                          <option value="${this.escapeHtml(s.id)}" ${s.id === item.kitchen_station_id ? "selected" : ""}>
                            ${this.escapeHtml(s.name)}
                          </option>
                        `).join("")}
                      </select>
                    </td>
                    <td>
                      <select class="form-control imp-row-veg" data-id="${this.escapeHtml(item.id)}">
                        <option value="null" ${item.is_veg === null || item.is_veg === undefined ? "selected" : ""}>Unconfirmed</option>
                        <option value="true" ${item.is_veg === true ? "selected" : ""}>Veg</option>
                        <option value="false" ${item.is_veg === false ? "selected" : ""}>Non-Veg</option>
                      </select>
                    </td>
                    <td>
                      <input type="number" class="form-control imp-row-price" data-id="${this.escapeHtml(item.id)}" min="0" step="0.01" placeholder="Price *" value="${item.price !== null && item.price !== undefined ? Number(item.price).toFixed(2) : ""}" style="${item.price_paise === null || item.price_paise === undefined ? "border-color:#EF4444; background:#FEF2F2;" : ""}" />
                    </td>
                    <td style="font-size:12px;">${Number(st.taxRate ?? job.tax_rate_percent ?? 5)}%</td>
                    <td>
                      <button type="button" class="btn btn-danger-outline btn-sm imp-row-remove" data-id="${this.escapeHtml(item.id)}">Remove</button>
                    </td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
      <div class="modal-footer" style="justify-content:space-between; flex-wrap:wrap;">
        <div style="font-size:12px; color:var(--text-muted);">
          <b>${validSelected.length}</b> of <b>${allRows.length}</b> dish(es) ready to save into Menu Catalog
          ${blockedSelected.length > 0 ? `<span style="color:#B45309;"> &middot; ${blockedSelected.length} selected item(s) still need category or price</span>` : ""}
        </div>
        <div style="display:flex; gap:10px;">
          <button type="button" id="imp-prev-reject-btn" class="btn btn-danger-outline">Reject Import</button>
          <button type="button" id="imp-prev-confirm-btn" class="btn btn-primary" ${validSelected.length === 0 ? "disabled" : ""}>
            Confirm &amp; Save ${validSelected.length} Dish(es)
          </button>
        </div>
      </div>
    `;

    document.getElementById("imp-prev-cat-filter").addEventListener("change", (e) => {
      st.categoryFilter = e.target.value;
      this.paintMenuImportPreviewModal();
    });
    document.getElementById("imp-prev-review-filter").addEventListener("change", (e) => {
      st.reviewFilter = e.target.value;
      this.paintMenuImportPreviewModal();
    });
    document.getElementById("imp-prev-toggle-pdf").addEventListener("click", () => {
      st.showPdf = !st.showPdf;
      this.paintMenuImportPreviewModal();
    });
    document.getElementById("imp-prev-toggle-add-item").addEventListener("click", () => {
      const form = document.getElementById("imp-prev-add-item-form");
      form.style.display = form.style.display === "none" ? "block" : "none";
    });
    document.getElementById("imp-prev-add-item-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = document.getElementById("imp-add-name").value.trim();
      const category_id = document.getElementById("imp-add-cat").value;
      const kitchen_station_id = document.getElementById("imp-add-station").value || null;
      const is_veg = document.getElementById("imp-add-veg").value === "true";
      const rawPrice = document.getElementById("imp-add-price").value;
      const price = rawPrice === "" ? null : Number(rawPrice);
      const description = document.getElementById("imp-add-desc").value.trim() || null;
      if (!name || !category_id) return;
      try {
        await ApiClient.addMenuImportItem(jobId, {
          category_id,
          kitchen_station_id,
          item_name: name,
          description,
          price,
          is_veg,
          is_selected: true
        });
        this.showToast(`Added '${name}' to import preview.`, "success");
        await this.renderMenuImportPreviewModal(jobId, st);
      } catch (err) {
        this.showToast(err.message || "Failed to add item.", "danger");
      }
    });

    document.getElementById("imp-prev-add-cat-btn").addEventListener("click", async () => {
      const newName = prompt("Enter new category name:");
      if (!newName || !newName.trim()) return;
      try {
        await ApiClient.updateMenuImportCategories(jobId, {
          categories: [{ category_name: newName.trim() }]
        });
        this.showToast(`Created category '${newName.trim()}' in preview.`, "success");
        await this.renderMenuImportPreviewModal(jobId, st);
      } catch (err) {
        this.showToast(err.message || "Failed to add category.", "danger");
      }
    });

    document.getElementById("imp-prev-rename-cat-btn").addEventListener("click", async () => {
      const targetId = st.categoryFilter || assignableCats[0]?.id || categories[0]?.id;
      const catObj = categories.find((c) => c.id === targetId);
      if (!catObj) return;
      const newName = prompt(`Rename category "${catObj.category_name}" to:`, catObj.category_name);
      if (!newName || !newName.trim() || newName.trim() === catObj.category_name) return;
      try {
        await ApiClient.updateMenuImportCategories(jobId, {
          categories: [{ id: catObj.id, category_name: newName.trim() }]
        });
        this.showToast(`Renamed category to '${newName.trim()}'.`, "success");
        await this.renderMenuImportPreviewModal(jobId, st);
      } catch (err) {
        this.showToast(err.message || "Failed to rename category.", "danger");
      }
    });

    const selectAllEl = document.getElementById("imp-prev-select-all");
    if (selectAllEl) {
      selectAllEl.addEventListener("change", async (e) => {
        const checked = e.target.checked;
        try {
          for (const { item } of filteredRows) {
            if (item.is_selected !== checked) {
              await ApiClient.updateMenuImportItem(jobId, item.id, { is_selected: checked });
            }
          }
          await this.renderMenuImportPreviewModal(jobId, st);
        } catch (err) {
          this.showToast(err.message || "Failed to update selection.", "danger");
        }
      });
    }

    const bindRowUpdate = (selector, eventName, buildPayload) => {
      container.querySelectorAll(selector).forEach((el) => {
        el.addEventListener(eventName, async () => {
          const itemId = el.dataset.id;
          try {
            await ApiClient.updateMenuImportItem(jobId, itemId, buildPayload(el));
            await this.renderMenuImportPreviewModal(jobId, st);
          } catch (err) {
            this.showToast(err.message || "Failed to update item.", "danger");
          }
        });
      });
    };

    bindRowUpdate(".imp-row-select", "change", (el) => ({ is_selected: el.checked }));
    bindRowUpdate(".imp-row-name", "change", (el) => ({ item_name: el.value.trim() }));
    bindRowUpdate(".imp-row-desc", "change", (el) => ({ description: el.value }));
    bindRowUpdate(".imp-row-cat", "change", (el) => ({ category_id: el.value }));
    bindRowUpdate(".imp-row-station", "change", (el) => ({ kitchen_station_id: el.value }));
    bindRowUpdate(".imp-row-veg", "change", (el) => {
      if (el.value === "null") return { clear_is_veg: true };
      return { is_veg: el.value === "true" };
    });
    bindRowUpdate(".imp-row-price", "change", (el) => ({
      price: el.value === "" ? undefined : Number(el.value)
    }));

    container.querySelectorAll(".imp-row-remove").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const itemId = btn.dataset.id;
        try {
          await ApiClient.updateMenuImportItem(jobId, itemId, { is_deleted: true, is_selected: false });
          await this.renderMenuImportPreviewModal(jobId, st);
        } catch (err) {
          this.showToast(err.message || "Failed to remove item.", "danger");
        }
      });
    });

    document.getElementById("imp-prev-reject-btn").addEventListener("click", async () => {
      try {
        await ApiClient.rejectMenuImportJob(jobId);
        if (this._lastUnresolvedImportJob?.id === jobId) {
          this._lastUnresolvedImportJob = null;
          this.renderAdminMenuSection();
        }
        this.closeModal();
        this.showToast("Menu import discarded without modifying Menu Catalog.", "info");
      } catch (err) {
        this.showToast(err.message || "Failed to reject import.", "danger");
      }
    });

    document.getElementById("imp-prev-confirm-btn").addEventListener("click", async () => {
      if (blockedSelected.length > 0) {
        this.showToast(
          `${blockedSelected.length} selected item(s) still lack a category or price and will be skipped unless fixed first.`,
          "warning"
        );
      }
      const confirmBtn = document.getElementById("imp-prev-confirm-btn");
      confirmBtn.disabled = true;
      confirmBtn.textContent = "Saving to Catalog...";
      try {
        const res = await ApiClient.approveMenuImportJob(jobId, {
          item_ids: validSelected.map(({ item }) => item.id),
          kitchen_station_id: st.stationId || null,
          tax_rate_percent: Number(st.taxRate ?? 5)
        });
        const refreshedJob = await ApiClient.getMenuImportJob(jobId).catch(() => null);
        if (refreshedJob && ((refreshedJob.unresolved_items_count || 0) > 0 || (refreshedJob.failed_pages || 0) > 0)) {
          this._lastUnresolvedImportJob = refreshedJob;
        } else if (this._lastUnresolvedImportJob?.id === jobId) {
          this._lastUnresolvedImportJob = null;
        }
        await this.renderMenuCatalogWorkspace({ silent: true });
        this.renderMenuImportReportModal(summary, res);
      } catch (err) {
        this.showToast(err.message || "Failed to save approved items.", "danger");
        confirmBtn.disabled = false;
        confirmBtn.textContent = `Confirm & Save ${validSelected.length} Dish(es)`;
      }
    });
  },

  renderMenuImportReportModal(previewSummary, approveResult) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.style.maxWidth = "680px";
    container.style.width = "92%";

    container.innerHTML = `
      <div class="modal-header">
        <b>Menu Import Report</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <div class="modal-body">
        <div style="padding:12px 14px; background:${(approveResult.failed_pages ?? 0) > 0 || approveResult.job_status === "partially_completed" ? "#FEF3C7; color:#92400E" : "#DCFCE7; color:#166534"}; border-radius:8px; font-size:13px; margin-bottom:14px;">
          ${this.escapeHtml(approveResult.message || "Menu import completed.")}
          ${(approveResult.failed_pages ?? 0) > 0 ? `<div style="margin-top:4px; font-weight:600;">Warning: ${approveResult.failed_pages} page(s) had extraction errors and require retry before the menu is complete.</div>` : ""}
        </div>
        <div style="display:grid; grid-template-columns:1fr 1fr; gap:10px; font-size:13px;">
          <div style="padding:10px 12px; border:1px solid var(--border-color); border-radius:8px;">
            <div style="font-weight:700; color:var(--primary); margin-bottom:6px;">Extraction &amp; Classification</div>
            <div>Total pages: <b>${approveResult.total_pages ?? previewSummary.total_pages}</b></div>
            <div>Processed pages: <b>${approveResult.processed_pages ?? previewSummary.processed_pages}</b></div>
            <div>Pages via OCR: <b>${approveResult.ocr_pages ?? previewSummary.ocr_pages}</b></div>
            <div>Failed pages: <b>${approveResult.failed_pages ?? previewSummary.failed_pages}</b></div>
            <div>Detected categories: <b>${previewSummary.total_categories}</b></div>
            <div>Detected dishes: <b>${previewSummary.total_items}</b> (${previewSummary.classified_items} classified)</div>
          </div>
          <div style="padding:10px 12px; border:1px solid var(--border-color); border-radius:8px;">
            <div style="font-weight:700; color:var(--primary); margin-bottom:6px;">Validation &amp; Database Save</div>
            <div>New categories created: <b>${approveResult.categories_created}</b></div>
            <div>Dishes saved to catalog: <b>${approveResult.items_created}</b></div>
            <div>Duplicates skipped: <b>${approveResult.items_skipped}</b></div>
            <div>Items without prices: <b>${previewSummary.missing_price_items}</b></div>
            <div>Uncertain / unclassified: <b>${previewSummary.uncertain_items}</b></div>
            <div>Job status: <b>${this.escapeHtml(approveResult.job_status || "approved")}</b></div>
          </div>
        </div>
      </div>
      <div class="modal-footer">
        <button type="button" class="btn btn-primary" onclick="App.closeModal()">Done &mdash; View Menu Catalog</button>
      </div>
    `;
  },

  confirmDeleteAllMenuItems() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can delete menu items.", "warning");
      return;
    }
    const count = this._adminState?.items?.length || 0;
    if (count === 0) return;
    this.showConfirmRemoveModal({
      title: "Delete All Menu Items",
      message: `Are you sure you want to delete all ${count} dish(es) from the menu?`,
      confirmLabel: "Delete All",
      onConfirm: async () => {
        try {
          const res = await ApiClient.deleteAllMenuItems();
          this.closeModal();
          this.showToast(res.message || "Deleted all menu items.", "success");
          await this.renderMenuCatalogWorkspace({ silent: true });
        } catch (err) {
          this.showToast(err.message || "Failed to delete menu items.", "danger");
        }
      }
    });
  },

  showManageCategoriesModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can manage categories.", "warning");
      return;
    }
    const categories = this._adminState?.categories || [];
    const items = this._adminState?.items || [];
    const countByCatId = {};
    items.forEach((it) => {
      countByCatId[it.category_id] = (countByCatId[it.category_id] || 0) + 1;
    });
    const emptyCats = categories.filter((c) => !countByCatId[c.id]);

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.style.maxWidth = "840px";
    container.style.width = "95%";

    container.innerHTML = `
      <div class="modal-header">
        <b>Manage Food Categories (${categories.length})</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <div class="modal-body" style="max-height:60vh; overflow-y:auto;">
        ${emptyCats.length > 0 ? `
          <div style="display:flex; justify-content:space-between; align-items:center; margin-bottom:12px; padding:10px 12px; background:#FEF3C7; border-radius:8px; font-size:13px;">
            <span><b>${emptyCats.length}</b> empty categor${emptyCats.length === 1 ? "y" : "ies"} with 0 dishes</span>
            <button type="button" id="delete-empty-cats-btn" class="btn btn-danger-outline btn-sm">Delete All Empty</button>
          </div>
        ` : ""}
        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th>Category</th>
                <th>Dishes</th>
                <th>Move Dishes To</th>
                <th style="text-align:right;">Actions</th>
              </tr>
            </thead>
            <tbody>
              ${categories.length === 0 ? `
                <tr><td colspan="4" style="text-align:center; color:var(--text-muted); padding:20px;">No categories found.</td></tr>
              ` : categories.map((c) => {
                const cnt = countByCatId[c.id] || 0;
                const otherCats = categories.filter((oc) => oc.id !== c.id);
                return `
                  <tr>
                    <td><b>${this.escapeHtml(c.name)}</b></td>
                    <td>${cnt}</td>
                    <td>
                      ${otherCats.length > 0 ? `
                        <div style="display:flex; gap:6px; align-items:center;">
                          <select class="form-control merge-cat-target" data-source-id="${this.escapeHtml(c.id)}" style="max-width:160px; padding:4px 6px; font-size:12px;">
                            ${otherCats.map((oc) => `<option value="${this.escapeHtml(oc.id)}">${this.escapeHtml(oc.name)}</option>`).join("")}
                          </select>
                          <button type="button" class="btn btn-outline btn-sm" onclick="App.mergeCategoryFromManager('${this.escapeHtml(c.id)}', '${this.escapeHtml(c.name).replace(/'/g, "\\'")}')">Move &amp; Remove</button>
                        </div>
                      ` : `<span style="font-size:12px; color:var(--text-muted);">-</span>`}
                    </td>
                    <td style="text-align:right; white-space:nowrap;">
                      <button type="button" class="btn btn-outline btn-sm" onclick="App.renameCategoryFromManager('${this.escapeHtml(c.id)}', '${this.escapeHtml(c.name).replace(/'/g, "\\'")}')">Rename</button>
                      <button type="button" class="btn btn-danger-outline btn-sm" onclick="App.deleteCategoryFromManager('${this.escapeHtml(c.id)}', '${this.escapeHtml(c.name).replace(/'/g, "\\'")}', ${cnt})">Delete</button>
                    </td>
                  </tr>
                `;
              }).join("")}
            </tbody>
          </table>
        </div>
      </div>
      <div class="modal-footer">
        <button type="button" class="btn btn-outline" onclick="App.closeModal()">Close</button>
      </div>
    `;

    const delEmptyBtn = document.getElementById("delete-empty-cats-btn");
    if (delEmptyBtn) {
      delEmptyBtn.addEventListener("click", async () => {
        delEmptyBtn.disabled = true;
        delEmptyBtn.textContent = "Deleting...";
        let deleted = 0;
        for (const c of emptyCats) {
          try {
            await ApiClient.deleteMenuCategory(c.id, false);
            deleted += 1;
          } catch {
            // Skip any that cannot be removed
          }
        }
        this.showToast(`Deleted ${deleted} empty categor${deleted === 1 ? "y" : "ies"}.`, "success");
        await this.renderMenuCatalogWorkspace({ silent: true });
        this.showManageCategoriesModal();
      });
    }
  },

  async renameCategoryFromManager(categoryId, currentName) {
    const nextName = prompt(`Rename category "${currentName}" to:`, currentName);
    if (!nextName || !nextName.trim() || nextName.trim() === currentName) return;
    try {
      await ApiClient.updateMenuCategory(categoryId, { name: nextName.trim() });
      this.showToast(`Renamed category to "${nextName.trim()}".`, "success");
      await this.renderMenuCatalogWorkspace({ silent: true });
      this.showManageCategoriesModal();
    } catch (err) {
      this.showToast(err.message || "Failed to rename category", "danger");
    }
  },

  async mergeCategoryFromManager(sourceId, sourceName) {
    const sel = document.querySelector(`.merge-cat-target[data-source-id="${sourceId}"]`);
    const targetId = sel?.value;
    if (!targetId) return;
    const targetLabel = sel.options[sel.selectedIndex]?.text || "selected category";
    if (!confirm(`Move all dishes from "${sourceName}" into "${targetLabel}" and remove "${sourceName}"?`)) {
      return;
    }
    try {
      const res = await ApiClient.mergeMenuCategory(sourceId, targetId);
      this.showToast(res.message || `Moved dishes into "${targetLabel}".`, "success");
      if (this._adminState?.menuCategoryFilter === sourceId) {
        this._adminState.menuCategoryFilter = targetId;
      }
      await this.renderMenuCatalogWorkspace({ silent: true });
      this.showManageCategoriesModal();
    } catch (err) {
      this.showToast(err.message || "Failed to merge category", "danger");
    }
  },

  async deleteCategoryFromManager(categoryId, categoryName, itemCount) {
    const force = itemCount > 0;
    if (force && !confirm(`Category "${categoryName}" has ${itemCount} dish(es). Delete this category and its dishes?`)) {
      return;
    }
    try {
      const res = await ApiClient.deleteMenuCategory(categoryId, force);
      this.showToast(res.message || `Deleted category "${categoryName}"`, "success");
      if (this._adminState?.menuCategoryFilter === categoryId) {
        this._adminState.menuCategoryFilter = "";
      }
      await this.renderMenuCatalogWorkspace({ silent: true });
      this.showManageCategoriesModal();
    } catch (err) {
      this.showToast(err.message || "Failed to delete category", "danger");
    }
  },

  showCategoryModal() {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    const nextOrder = (this._adminState?.categories?.length || 0) + 1;

    container.innerHTML = `
      <div class="modal-header">
        <b>Add Food Category</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="category-form">
        <div class="modal-body">
          <div class="form-group">
            <label class="form-label" for="cat-name">Category Name</label>
            <input type="text" id="cat-name" class="form-control" required placeholder="e.g. Healthy &amp; Diet Specials" />
          </div>
          <div class="form-group">
            <label class="form-label" for="cat-order">Display Order</label>
            <input type="number" id="cat-order" class="form-control" min="0" value="${nextOrder}" />
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">Create Category</button>
        </div>
      </form>
    `;

    document.getElementById("category-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payload = {
        name: document.getElementById("cat-name").value.trim(),
        display_order: parseInt(document.getElementById("cat-order").value || "0", 10),
        is_active: true
      };
      try {
        await ApiClient.createMenuCategory(payload);
        this.closeModal();
        this.showToast(`Created category '${payload.name}'`, "success");
        this.renderMenuCatalogWorkspace({ silent: true });
      } catch (err) {
        this.showToast(err.message || "Failed to create category", "danger");
      }
    });
  },

  // 6. BILLING & FOLIO MANAGEMENT MODULE
  renderActiveRoomFoliosTableHtml(bookings) {
    return `
      <div class="table-responsive">
        <table class="data-table">
          <thead>
            <tr>
              <th>Booking #</th>
              <th>Room</th>
              <th>Guest Name</th>
              <th>Check-in Date</th>
              <th>Advance Paid</th>
              <th>Actions</th>
            </tr>
          </thead>
          <tbody>
            ${bookings.length === 0 ? `
              <tr><td colspan="6" style="text-align:center; color:var(--text-muted); padding:20px;">No active room folios pending settlement.</td></tr>
            ` : bookings.map(b => `
              <tr>
                <td><b>${this.escapeHtml(b.booking_code)}</b></td>
                <td><b>Room ${this.escapeHtml(b.room.room_number)}</b></td>
                <td>${this.escapeHtml(b.customer.name)} (${this.escapeHtml(b.customer.phone)})</td>
                <td>${new Date(b.check_in_time).toLocaleDateString()}</td>
                <td><span style="color:var(--success); font-weight:600;">${this.formatPaise(b.advance_paid_paise)}</span></td>
                <td>
                  <button class="btn btn-primary btn-sm" onclick="App.showFolioModal({ room_booking_id: '${this.escapeHtml(b.id)}' })">View Folio &amp; Checkout</button>
                </td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>
    `;
  },

  renderSavedInvoicesCardHtml({ title, invoices, invoiceFilters = {}, showTypeFilter = true, targetModule = "billing" }) {
    const hasActiveFilters = Boolean(invoiceFilters.search || (showTypeFilter && invoiceFilters.bill_type) || invoiceFilters.payment_status);
    return `
      <div class="card">
        <div class="card-header" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px;">
          <span class="card-title" id="stored-invoices-title">${title} (${invoices.length})</span>
          <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
            <input
              type="text"
              id="billing-invoice-search"
              class="form-control"
              style="width:210px; padding:7px 12px; font-size:13px; line-height:1.4;"
              placeholder="Search Invoice #, Guest, Phone"
              value="${this.escapeHtml(invoiceFilters.search || "")}"
              onkeydown="if (event.key === 'Enter') App.applyInvoiceFilters('${targetModule}')"
            />
            ${showTypeFilter ? `
              <select id="billing-invoice-type" class="form-control" style="width:175px; padding:7px 12px; font-size:13px; line-height:1.4;" onchange="App.applyInvoiceFilters('${targetModule}')">
                <option value="" ${!invoiceFilters.bill_type ? "selected" : ""}>All Bills (Food &amp; Room)</option>
                <option value="restaurant" ${invoiceFilters.bill_type === "restaurant" ? "selected" : ""}>Food / Restaurant</option>
                <option value="hotel_folio" ${invoiceFilters.bill_type === "hotel_folio" ? "selected" : ""}>Room / Hotel Folio</option>
              </select>
            ` : ""}
            <select id="billing-invoice-status" class="form-control" style="width:145px; padding:7px 12px; font-size:13px; line-height:1.4;" onchange="App.applyInvoiceFilters('${targetModule}')">
              <option value="" ${!invoiceFilters.payment_status ? "selected" : ""}>All Statuses</option>
              <option value="paid" ${invoiceFilters.payment_status === "paid" ? "selected" : ""}>Paid</option>
              <option value="partial" ${invoiceFilters.payment_status === "partial" ? "selected" : ""}>Partial</option>
              <option value="pending" ${invoiceFilters.payment_status === "pending" ? "selected" : ""}>Pending</option>
            </select>
            <button type="button" class="btn btn-primary btn-sm" onclick="App.applyInvoiceFilters('${targetModule}')">Search</button>
            ${hasActiveFilters ? `
              <button type="button" class="btn btn-outline btn-sm" onclick="App.resetInvoiceFilters('${targetModule}')">Reset</button>
            ` : ""}
          </div>
        </div>
        <div style="padding:20px;">
          <div class="table-responsive">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Invoice #</th>
                  <th>Date &amp; Time</th>
                  <th>Type / Source</th>
                  <th>Guest</th>
                  <th>Total</th>
                  <th>Paid / Balance</th>
                  <th>Status</th>
                  <th>Actions</th>
                </tr>
              </thead>
              <tbody id="stored-invoices-tbody">
                ${this.renderSavedInvoicesRowsHtml(invoices)}
              </tbody>
            </table>
          </div>
        </div>
      </div>
    `;
  },

  async renderBillingView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading billing overview...</div>`;

    try {
      const invoiceFilters = this._invoiceFilters || {};
      const effectiveQuery = { ...invoiceFilters, bill_type: "restaurant" };
      const [billRequests, orders, storedInvoices] = await Promise.all([
        typeof ApiClient.getBillRequests === "function" ? ApiClient.getBillRequests() : Promise.resolve([]),
        ApiClient.getOrders("served"),
        typeof ApiClient.getInvoices === "function" ? ApiClient.getInvoices(effectiveQuery) : Promise.resolve([])
      ]);
      const invoices = Array.isArray(storedInvoices) ? storedInvoices : [];
      const paidOrderIds = new Set(
        invoices
          .filter((inv) => inv.order_id && inv.payment_status === "paid")
          .map((inv) => inv.order_id)
      );
      const transferredBills = (Array.isArray(billRequests) ? billRequests : [])
        .filter((o) => !paidOrderIds.has(o.id));
      const servedOrders = (Array.isArray(orders) ? orders : [])
        .filter((o) => !o.bill_requested && !paidOrderIds.has(o.id));
      this._pendingBillRequests = transferredBills;
      this.updateBillingBadgeCount(transferredBills.length);

      container.innerHTML = `
        <div class="card ${transferredBills.length > 0 ? "bill-transfer-card" : ""}">
          <div class="card-header">
            <span class="card-title">Transferred Bill Requests from Waiters (${transferredBills.length})</span>
            ${transferredBills.length > 0 ? `<span class="badge badge-warning">Action Required</span>` : ""}
          </div>
          <div style="padding:20px;">
            <div class="table-responsive">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Order #</th>
                    <th>Destination</th>
                    <th>Waiter</th>
                    <th>Requested At</th>
                    <th>Items</th>
                    <th>Status</th>
                    <th>Total</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  ${transferredBills.length === 0 ? `
                    <tr><td colspan="8" style="text-align:center; color:var(--text-muted); padding:20px;">No pending bill requests from waiters.</td></tr>
                  ` : transferredBills.map((o) => {
                    const dest = o.table_number
                      ? `Table ${this.escapeHtml(o.table_number)}`
                      : (o.room_number ? `Room ${this.escapeHtml(o.room_number)}` : "Takeaway");
                    const reqBy = o.bill_requested_by_name || o.waiter_name || "Waiter";
                    const reqTime = o.bill_requested_at ? new Date(o.bill_requested_at).toLocaleTimeString([], { hour: "2-digit", minute: "2-digit" }) : "Just now";
                    const settleTarget = o.room_booking_id
                      ? `{ room_booking_id: '${this.escapeHtml(o.room_booking_id)}' }`
                      : `{ order_id: '${this.escapeHtml(o.id)}' }`;
                    return `
                      <tr class="bill-transfer-row">
                        <td><b>${this.escapeHtml(o.order_number)}</b></td>
                        <td>
                          <b>${dest}</b>
                          <span class="badge badge-warning" style="margin-left:6px;">Waiting Bill</span>
                        </td>
                        <td>${this.escapeHtml(reqBy)}</td>
                        <td>${this.escapeHtml(reqTime)}</td>
                        <td>${(o.items || []).length} Dishes</td>
                        <td><span class="badge badge-info">${this.escapeHtml(o.status)}</span></td>
                        <td><b>${this.formatPaise(o.total_paise)}</b></td>
                        <td>
                          <button class="btn btn-accent btn-sm" onclick="App.showFolioModal(${settleTarget})">Settle &amp; Print Bill</button>
                        </td>
                      </tr>
                    `;
                  }).join("")}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Active Food Bills to Settle</span>
          </div>
          <div style="padding:20px;">
            <h4 style="font-size:14px; margin-bottom:12px; color:var(--primary);">Served Food &amp; Dine-in Orders (${servedOrders.length})</h4>
            <div class="table-responsive">
              <table class="data-table">
                <thead>
                  <tr>
                    <th>Order #</th>
                    <th>Destination</th>
                    <th>Items</th>
                    <th>Total</th>
                    <th>Actions</th>
                  </tr>
                </thead>
                <tbody>
                  ${servedOrders.length === 0 ? `
                    <tr><td colspan="5" style="text-align:center; color:var(--text-muted); padding:20px;">No other served dine-in orders waiting for settlement.</td></tr>
                  ` : servedOrders.map(o => `
                    <tr>
                      <td><b>${this.escapeHtml(o.order_number)}</b></td>
                      <td>Table ${this.escapeHtml(o.table_number || "Takeaway")}</td>
                      <td>${o.items.length} Dishes</td>
                      <td><b>${this.formatPaise(o.total_paise)}</b></td>
                      <td>
                        <button class="btn btn-accent btn-sm" onclick="App.showFolioModal({ order_id: '${this.escapeHtml(o.id)}' })">Settle Bill</button>
                      </td>
                    </tr>
                  `).join("")}
                </tbody>
              </table>
            </div>
          </div>
        </div>

        ${this.renderSavedInvoicesCardHtml({
          title: "Saved Food Bills &amp; Invoices History",
          invoices,
          invoiceFilters,
          showTypeFilter: false,
          targetModule: "billing"
        })}
      `;
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  renderSavedInvoicesRowsHtml(invoices) {
    if (!invoices || invoices.length === 0) {
      return `<tr><td colspan="8" style="text-align:center; color:var(--text-muted); padding:24px;">No stored bills match the current filter.</td></tr>`;
    }
    return invoices.map((inv) => {
      const isFolio = inv.bill_type === "hotel_folio" || Boolean(inv.room_booking_id);
      const sourceDetail = isFolio
        ? `Hotel Folio${inv.room_number ? ` · Room ${this.escapeHtml(inv.room_number)}` : ""}`
        : `Restaurant${inv.table_number ? ` · Table ${this.escapeHtml(inv.table_number)}` : (inv.order_number ? ` · ${this.escapeHtml(inv.order_number)}` : "")}`;
      const statusBadgeClass = inv.payment_status === "paid"
        ? "badge-success"
        : (inv.payment_status === "partial" ? "badge-warning" : "badge-danger");
      const createdLabel = inv.created_at ? new Date(inv.created_at).toLocaleString() : "-";
      return `
        <tr>
          <td><b>${this.escapeHtml(inv.invoice_number)}</b></td>
          <td>${this.escapeHtml(createdLabel)}</td>
          <td>${sourceDetail}</td>
          <td>${this.escapeHtml(inv.customer_name || "Guest")}${inv.customer_phone ? ` (${this.escapeHtml(inv.customer_phone)})` : ""}</td>
          <td><b>${this.formatPaise(inv.net_payable_paise)}</b></td>
          <td>
            <span style="color:var(--success); font-weight:600;">${this.formatPaise(inv.paid_amount_paise)}</span>
            ${inv.balance_amount_paise > 0 ? `<div style="font-size:11px; color:var(--danger);">Due: ${this.formatPaise(inv.balance_amount_paise)}</div>` : ""}
          </td>
          <td><span class="badge ${statusBadgeClass}">${this.escapeHtml(inv.payment_status)}</span></td>
          <td style="display:flex; gap:6px; flex-wrap:wrap;">
            <button type="button" class="btn btn-outline btn-sm" onclick="App.showSavedInvoiceModal('${this.escapeHtml(inv.id)}')">View Bill</button>
            <button type="button" class="btn btn-primary btn-sm" onclick="App.showInvoiceReceiptModal('${this.escapeHtml(inv.id)}')">Receipt</button>
            ${inv.balance_amount_paise > 0 ? `
              <button type="button" class="btn btn-accent btn-sm" onclick="App.openBalancePaymentModal('${this.escapeHtml(inv.id)}')">Collect Due</button>
            ` : ""}
          </td>
        </tr>
      `;
    }).join("");
  },

  async applyInvoiceFilters() {
    const search = document.getElementById("billing-invoice-search")?.value?.trim() || "";
    const bill_type = document.getElementById("billing-invoice-type")?.value || "";
    const payment_status = document.getElementById("billing-invoice-status")?.value || "";
    this._invoiceFilters = { search, bill_type, payment_status };
    await this.renderBillingView();
  },

  async resetInvoiceFilters() {
    this._invoiceFilters = {};
    await this.renderBillingView();
  },

  async showSavedInvoiceModal(invoiceId) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Loading saved bill...</div>`;

    try {
      const inv = await ApiClient.getInvoice(invoiceId);
      const isFolio = inv.bill_type === "hotel_folio" || Boolean(inv.room_booking_id);
      const sourceLabel = isFolio
        ? `Room ${this.escapeHtml(inv.room_number || "-")}${inv.booking_code ? ` (${this.escapeHtml(inv.booking_code)})` : ""}`
        : `${inv.table_number ? `Table ${this.escapeHtml(inv.table_number)}` : "Takeaway"}${inv.order_number ? ` (${this.escapeHtml(inv.order_number)})` : ""}`;
      const payments = Array.isArray(inv.payments) ? inv.payments : [];

      container.innerHTML = `
        <div class="modal-header">
          <div>
            <b style="font-size:18px;">Saved Bill: ${this.escapeHtml(inv.invoice_number)}</b>
            <div style="font-size:12px; color:var(--text-muted); margin-top:2px;">
              ${new Date(inv.created_at).toLocaleString()} · ${sourceLabel}
            </div>
          </div>
          <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <div class="modal-body">
          ${this.renderBillBreakdownHtml({
            ...inv,
            advance_paid_paise: inv.advance_adjusted_paise
          })}
          <div style="background:#F8FAFC; padding:12px 16px; border-radius:8px; font-size:13px; margin-bottom:16px; display:flex; justify-content:space-between; flex-wrap:wrap; gap:12px;">
            ${inv.discount_paise > 0 ? `<span>Discount${inv.discount_reason ? ` (${this.escapeHtml(inv.discount_reason)})` : ""}: <b>-${this.formatPaise(inv.discount_paise)}</b></span>` : ""}
            <span>Paid: <b style="color:var(--success);">${this.formatPaise(inv.paid_amount_paise)}</b></span>
            <span>Balance Due: <b style="color:${inv.balance_amount_paise > 0 ? "var(--danger)" : "var(--success)"};">${this.formatPaise(inv.balance_amount_paise)}</b></span>
            <span>Status: <b style="text-transform:uppercase;">${this.escapeHtml(inv.payment_status)}</b></span>
          </div>
          <h4 style="font-size:14px; margin-bottom:8px; color:var(--primary);">Recorded Payments (${payments.length})</h4>
          <div class="table-responsive">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Time</th>
                  <th>Method</th>
                  <th>Type</th>
                  <th>Reference</th>
                  <th>Amount</th>
                </tr>
              </thead>
              <tbody>
                ${payments.length === 0 ? `
                  <tr><td colspan="5" style="text-align:center; color:var(--text-muted); padding:14px;">No payments recorded against this bill yet.</td></tr>
                ` : payments.map((p) => `
                  <tr>
                    <td>${new Date(p.payment_time).toLocaleString()}</td>
                    <td>${this.escapeHtml(this.formatPaymentChannelLabel(p.payment_method))}</td>
                    <td>${this.escapeHtml(p.payment_type)}</td>
                    <td>${this.escapeHtml(p.transaction_reference || "-")}</td>
                    <td><b>${this.formatPaise(p.amount_paise)}</b></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Close</button>
          ${inv.balance_amount_paise > 0 ? `
            <button type="button" class="btn btn-accent" onclick="App.openBalancePaymentModal('${this.escapeHtml(inv.id)}')">Collect Balance</button>
          ` : ""}
          <button type="button" class="btn btn-primary" onclick="App.showInvoiceReceiptModal('${this.escapeHtml(inv.id)}')">🖨️ Reprint Receipt</button>
        </div>
      `;
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async showInvoiceReceiptModal(invoiceId) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Loading 80mm receipt...</div>`;

    try {
      const receipt = await ApiClient.getThermalReceiptText(invoiceId);
      container.innerHTML = `
        <div class="modal-header">
          <b>Thermal Receipt Preview (80mm)</b>
          <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <div class="modal-body" style="background:#F1F5F9; padding:20px; text-align:center;">
          <div class="receipt-paper">${this.escapeHtml(receipt.receipt_text)}</div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Close</button>
          <button type="button" class="btn btn-primary" onclick="window.print()">🖨️ Direct Print</button>
        </div>
      `;
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async openBalancePaymentModal(invoiceId) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Loading balance details...</div>`;

    try {
      const inv = await ApiClient.getInvoice(invoiceId);
      const duePaise = Math.max(0, Number(inv.balance_amount_paise || 0));
      container.innerHTML = `
        <div class="modal-header">
          <b>Collect Balance Payment: ${this.escapeHtml(inv.invoice_number)}</b>
          <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <form id="balance-payment-form">
          <div class="modal-body">
            <div style="margin-bottom:14px; font-size:13px; color:var(--text-muted);">
              Guest: <b style="color:var(--primary);">${this.escapeHtml(inv.customer_name || "Guest")}</b> · Outstanding Due: <b style="color:var(--danger);">${this.formatPaise(duePaise)}</b>
            </div>
            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="bal-pay-method">Payment Method</label>
                <select id="bal-pay-method" class="form-control" required>
                  <option value="cash">Cash</option>
                  <option value="upi">UPI</option>
                  <option value="card_credit">Credit Card</option>
                  <option value="card_debit">Debit Card</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label" for="bal-pay-amount">Amount Collected (₹)</label>
                <input type="number" id="bal-pay-amount" class="form-control" min="0.01" max="${(duePaise / 100).toFixed(2)}" step="0.01" value="${(duePaise / 100).toFixed(2)}" required />
              </div>
            </div>
            <div class="form-group" style="margin-bottom:0;">
              <label class="form-label" for="bal-pay-ref">Transaction Reference (Optional)</label>
              <input type="text" id="bal-pay-ref" class="form-control" placeholder="e.g. UPI/TXN/12345" />
            </div>
            <div id="bal-upi-qr-box" style="display:none; margin-top:14px;"></div>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline" onclick="App.showSavedInvoiceModal('${this.escapeHtml(inv.id)}')">Back</button>
            <button type="submit" id="bal-pay-submit" class="btn btn-accent">Record Payment</button>
          </div>
        </form>
      `;

      const upiGuard = this.bindUpiQrPanel({
        methodSelect: document.getElementById("bal-pay-method"),
        amountInput: document.getElementById("bal-pay-amount"),
        containerEl: document.getElementById("bal-upi-qr-box"),
        submitBtn: document.getElementById("bal-pay-submit"),
        note: `Invoice ${inv.invoice_number || ""}`.trim()
      });

      document.getElementById("balance-payment-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        if (!upiGuard.isConfirmed()) {
          this.showToast("Please confirm the customer has scanned and paid via UPI before recording payment.", "warning");
          return;
        }
        const btn = document.getElementById("bal-pay-submit");
        btn.disabled = true;
        btn.textContent = "Recording...";
        try {
          const amountPaise = Math.max(0, Math.round(parseFloat(document.getElementById("bal-pay-amount").value || "0") * 100));
          const method = document.getElementById("bal-pay-method").value;
          const ref = document.getElementById("bal-pay-ref").value.trim() || upiGuard.getCardRef() || null;
          await ApiClient.recordPayment({
            invoice_id: inv.id,
            payment_type: amountPaise >= duePaise ? "settlement" : "partial",
            payment_method: method,
            amount_paise: amountPaise,
            transaction_reference: ref
          });
          this.showToast(`Payment recorded for ${inv.invoice_number}`, "success");
          await this.showInvoiceReceiptModal(inv.id);
          await this.navigate(this.activeModule);
        } catch (err) {
          this.showToast(`Failed: ${err.message}`, "danger");
          btn.disabled = false;
          btn.textContent = "Record Payment";
        }
      });
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  // 7. INVENTORY MODULE
  async renderInventoryView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading inventory...</div>`;

    try {
      const ingredients = await ApiClient.getIngredients();
      const alerts = await ApiClient.getLowStockAlerts();
      this._inventoryIngredients = ingredients;
      const isAdmin = this.isAdmin();

      container.innerHTML = `
        ${alerts.length > 0 ? `
          <div style="background:#FEE2E2; border:1px solid #F87171; padding:16px; border-radius:8px; margin-bottom:20px; color:#991B1B;">
            ⚠️ <b>Low Stock Warning:</b> ${alerts.map(a => `${this.escapeHtml(a.name)} (${a.current_stock} ${this.escapeHtml(a.unit)} remaining, reorder at ${a.reorder_level})`).join(" · ")}
          </div>
        ` : ''}

        <div class="card">
          <div class="card-header">
            <span class="card-title">Kitchen Raw Materials &amp; Inventory (${ingredients.length})</span>
          </div>
          <div class="table-responsive">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Item Name</th>
                  <th>Current Stock</th>
                  <th>Unit</th>
                  <th>Reorder Level</th>
                  <th>Unit Cost</th>
                  <th>Status</th>
                  ${isAdmin ? `<th>Actions</th>` : ""}
                </tr>
              </thead>
              <tbody>
                ${ingredients.map(ing => `
                  <tr>
                    <td><b>${this.escapeHtml(ing.name)}</b></td>
                    <td><b>${ing.current_stock_quantity}</b></td>
                    <td>${this.escapeHtml(ing.unit)}</td>
                    <td>${ing.reorder_level} ${this.escapeHtml(ing.unit)}</td>
                    <td>${this.formatPaise(ing.cost_per_unit_paise)}</td>
                    <td>
                      <span class="badge ${ing.current_stock_quantity <= ing.reorder_level ? 'badge-danger' : 'badge-success'}">
                        ${ing.current_stock_quantity <= ing.reorder_level ? 'LOW STOCK' : 'ADEQUATE'}
                      </span>
                    </td>
                    ${isAdmin ? `
                      <td>
                        <button type="button" class="btn btn-outline btn-sm" onclick="App.showEditIngredientModal('${this.escapeHtml(ing.id)}')">Edit</button>
                      </td>
                    ` : ""}
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  showEditIngredientModal(ingredientId) {
    if (!this.isAdmin()) {
      this.showToast("Only admins can edit inventory items.", "warning");
      return;
    }

    const ing = (this._inventoryIngredients || []).find((x) => x.id === ingredientId);
    if (!ing) {
      this.showToast("Inventory item not found.", "danger");
      return;
    }

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";

    container.innerHTML = `
      <div class="modal-header">
        <b>Edit Inventory Item</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="edit-ingredient-form">
        <div class="modal-body">
          <div class="form-group">
            <label class="form-label" for="edit-ing-name">Item Name *</label>
            <input type="text" id="edit-ing-name" class="form-control" required value="${this.escapeHtml(ing.name)}" />
          </div>
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:12px;">
            <div class="form-group">
              <label class="form-label" for="edit-ing-stock">Current Stock *</label>
              <input type="number" id="edit-ing-stock" class="form-control" required min="0" step="0.01" value="${Number(ing.current_stock_quantity)}" />
            </div>
            <div class="form-group">
              <label class="form-label" for="edit-ing-unit">Unit *</label>
              <input type="text" id="edit-ing-unit" class="form-control" required maxlength="20" value="${this.escapeHtml(ing.unit)}" />
            </div>
          </div>
          <div style="display:grid; grid-template-columns:1fr 1fr; gap:12px;">
            <div class="form-group">
              <label class="form-label" for="edit-ing-reorder">Reorder Level *</label>
              <input type="number" id="edit-ing-reorder" class="form-control" required min="0" step="0.01" value="${Number(ing.reorder_level)}" />
            </div>
            <div class="form-group">
              <label class="form-label" for="edit-ing-cost">Unit Cost (₹) *</label>
              <input type="number" id="edit-ing-cost" class="form-control" required min="0" step="0.01" value="${(Number(ing.cost_per_unit_paise || 0) / 100).toFixed(2)}" />
            </div>
          </div>
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" class="btn btn-primary">Save Changes</button>
        </div>
      </form>
    `;

    document.getElementById("edit-ingredient-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const name = document.getElementById("edit-ing-name").value.trim();
      const unit = document.getElementById("edit-ing-unit").value.trim();
      const currentStock = parseFloat(document.getElementById("edit-ing-stock").value);
      const reorderLevel = parseFloat(document.getElementById("edit-ing-reorder").value);
      const costRupees = parseFloat(document.getElementById("edit-ing-cost").value);

      if (!name || !unit) {
        this.showToast("Item name and unit are required.", "warning");
        return;
      }
      if (!Number.isFinite(currentStock) || currentStock < 0 || !Number.isFinite(reorderLevel) || reorderLevel < 0 || !Number.isFinite(costRupees) || costRupees < 0) {
        this.showToast("Stock, reorder level, and unit cost must be non-negative numbers.", "warning");
        return;
      }

      try {
        await ApiClient.updateIngredient(ing.id, {
          name,
          unit,
          current_stock_quantity: currentStock,
          reorder_level: reorderLevel,
          cost_per_unit_paise: Math.round(costRupees * 100)
        });
        this.closeModal();
        this.showToast(`'${name}' updated successfully`, "success");
        this.renderInventoryView();
      } catch (err) {
        this.showToast(err.message || "Failed to update inventory item", "danger");
      }
    });
  },

  // 8. REPORTS MODULE
  async renderReportsView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Generating financial reports...</div>`;

    try {
      const today = new Date().toISOString().split("T")[0];
      const sales = await ApiClient.getSalesReport("2026-01-01", today);
      const gst = await ApiClient.getGstReport();
      const pl = await ApiClient.getProfitLoss();

      container.innerHTML = `
        <div class="metrics-grid">
          <div class="metric-card">
            <span class="metric-title">Taxable Turnover</span>
            <div class="metric-value">${this.formatPaise(gst.taxable_turnover_paise)}</div>
            <div class="metric-footer">B2C Invoices: ${gst.b2c_invoices_count}</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">GST Tax Liability</span>
            <div class="metric-value" style="color:var(--warning);">${this.formatPaise(gst.total_gst_liability_paise)}</div>
            <div class="metric-footer">CGST: ${this.formatPaise(gst.cgst_liability_paise)} | SGST: ${this.formatPaise(gst.sgst_liability_paise)}</div>
          </div>
          <div class="metric-card">
            <span class="metric-title">Net Business Profit</span>
            <div class="metric-value" style="color:var(--success);">${this.formatPaise(pl.net_profit_paise)}</div>
            <div class="metric-footer">Operating Margin: ${pl.profit_margin_percent}%</div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Recent Invoices Ledger (${sales.records.length})</span>
            ${this.isAdmin() ? `<button type="button" class="btn btn-primary btn-sm" onclick="App.showGstSettingsModal()">Set GST Rates</button>` : ""}
          </div>
          <div class="table-responsive">
            <table class="data-table">
              <thead>
                <tr>
                  <th>Invoice #</th>
                  <th>Date</th>
                  <th>Customer</th>
                  <th>Type</th>
                  <th>Subtotal</th>
                  <th>GST</th>
                  <th>Total</th>
                  <th>Status</th>
                </tr>
              </thead>
              <tbody>
                ${sales.records.length === 0 ? `
                  <tr><td colspan="8" style="text-align:center; color:var(--text-muted); padding:24px;">No invoices recorded for this period.</td></tr>
                ` : sales.records.map(r => `
                  <tr>
                    <td><b>${this.escapeHtml(r.invoice_number)}</b></td>
                    <td>${this.escapeHtml(r.date)}</td>
                    <td>${this.escapeHtml(r.customer_name)}</td>
                    <td><span class="badge badge-neutral">${this.escapeHtml(r.type)}</span></td>
                    <td>${this.formatPaise(r.subtotal_paise)}</td>
                    <td>${this.formatPaise(r.tax_paise)}</td>
                    <td><b>${this.formatPaise(r.total_paise)}</b></td>
                    <td><span class="badge ${r.status === 'paid' ? 'badge-success' : (r.status === 'partial' ? 'badge-warning' : 'badge-neutral')}">${this.escapeHtml(r.status)}</span></td>
                  </tr>
                `).join("")}
              </tbody>
            </table>
          </div>
        </div>
      `;
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async showGstSettingsModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can configure GST rates.", "warning");
      return;
    }

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:28px; text-align:center;">Loading GST settings...</div>`;

    try {
      const data = await ApiClient.getGstSettings();
      const halfRest = (Number(data.restaurant_gst_rate || 0) / 2).toFixed(2).replace(/\.00$/, "");

      container.innerHTML = `
        <div class="modal-header">
          <b>Admin GST Rate Settings</b>
          <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <form id="gst-settings-form">
          <div class="modal-body">
            <div class="form-group">
              <label class="form-label" for="gst-restaurant-rate">Restaurant / Food Menu GST Rate (%)</label>
              <div style="display:flex; gap:12px; align-items:center;">
                <input type="number" id="gst-restaurant-rate" class="form-control" style="max-width:140px;" required min="0" max="28" step="0.5" value="${data.restaurant_gst_rate}" />
                <span id="gst-restaurant-split" style="font-size:12px; color:var(--text-muted);">
                  CGST: ${halfRest}% + SGST: ${halfRest}%
                </span>
              </div>
              <label class="checkbox-inline" style="margin-top:8px;">
                <input type="checkbox" id="gst-apply-all-menu" checked />
                <span>Apply this GST rate to all ${data.menu_items_count} Food Menu items</span>
              </label>
            </div>

            <hr style="border:none; border-top:1px solid var(--border); margin:16px 0;" />

            <div class="form-group">
              <label class="form-label" for="gst-room-default-rate">Default Hotel Room GST Rate (%)</label>
              <div style="display:flex; gap:12px; align-items:center;">
                <input type="number" id="gst-room-default-rate" class="form-control" style="max-width:140px;" required min="0" max="28" step="0.5" value="${data.hotel_room_gst_rate}" />
                <label class="checkbox-inline">
                  <input type="checkbox" id="gst-apply-all-rooms" />
                  <span>Apply default to all Room Categories</span>
                </label>
              </div>
            </div>

            <div class="form-group" style="margin-bottom:0;">
              <label class="form-label">Room Category GST Rates (%)</label>
              <div style="display:flex; flex-direction:column; gap:8px;">
                ${(data.room_categories || []).map((cat) => `
                  <div style="display:flex; justify-content:space-between; align-items:center; gap:12px; padding:8px 10px; background:#F8FAFC; border:1px solid var(--border); border-radius:8px;">
                    <div>
                      <div style="font-weight:600; font-size:13px;">${this.escapeHtml(cat.name)}</div>
                      <div style="font-size:11px; color:var(--text-muted);">${this.escapeHtml(cat.code)} · ${this.formatPaise(cat.base_price_paise)}/night</div>
                    </div>
                    <input
                      type="number"
                      class="form-control gst-room-cat-input"
                      data-cat-id="${this.escapeHtml(cat.id)}"
                      style="max-width:100px;"
                      required
                      min="0"
                      max="28"
                      step="0.5"
                      value="${cat.tax_rate_percent}"
                    />
                  </div>
                `).join("")}
              </div>
            </div>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
            <button type="submit" class="btn btn-primary">Save GST Rates</button>
          </div>
        </form>
      `;

      const restInput = document.getElementById("gst-restaurant-rate");
      const splitEl = document.getElementById("gst-restaurant-split");
      restInput.addEventListener("input", () => {
        const val = parseFloat(restInput.value || "0");
        const half = (Math.max(0, val) / 2).toFixed(2).replace(/\.00$/, "");
        splitEl.textContent = `CGST: ${half}% + SGST: ${half}%`;
      });

      const roomDefaultInput = document.getElementById("gst-room-default-rate");
      const applyAllRoomsCb = document.getElementById("gst-apply-all-rooms");
      const syncRoomCategoryInputs = () => {
        if (!applyAllRoomsCb.checked) return;
        const val = roomDefaultInput.value;
        document.querySelectorAll(".gst-room-cat-input").forEach((inp) => {
          inp.value = val;
        });
      };
      applyAllRoomsCb.addEventListener("change", syncRoomCategoryInputs);
      roomDefaultInput.addEventListener("input", syncRoomCategoryInputs);

      document.getElementById("gst-settings-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const restaurantGstRate = parseFloat(restInput.value || "0");
        const hotelRoomGstRate = parseFloat(roomDefaultInput.value || "0");
        const applyToAllMenu = document.getElementById("gst-apply-all-menu").checked;
        const applyToAllRooms = applyAllRoomsCb.checked;

        const roomCategoryRates = [];
        document.querySelectorAll(".gst-room-cat-input").forEach((inp) => {
          roomCategoryRates.push({
            id: inp.dataset.catId,
            tax_rate_percent: parseFloat(inp.value || "0")
          });
        });

        try {
          await ApiClient.updateGstSettings({
            restaurant_gst_rate: restaurantGstRate,
            hotel_room_gst_rate: hotelRoomGstRate,
            apply_to_all_menu_items: applyToAllMenu,
            apply_to_all_room_categories: applyToAllRooms,
            room_category_rates: roomCategoryRates
          });
          this.closeModal();
          this.showToast("GST rates updated successfully", "success");
          this.navigate(this.activeModule);
        } catch (err) {
          this.showToast(err.message || "Failed to update GST rates", "danger");
        }
      });
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },
  async renderUsersCustomersView() {
    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading users and customers...</div>`;

    try {
      const [users, customers] = await Promise.all([
        ApiClient.getUsers(),
        ApiClient.getCustomers()
      ]);

      this._directoryState = { users, customers, search: "" };

      container.innerHTML = `
        <div class="filter-bar" style="margin-bottom:20px; display:flex; justify-content:space-between; align-items:center; gap:12px; flex-wrap:wrap;">
          <input
            type="text"
            id="directory-search-input"
            class="form-control"
            placeholder="Search users or customers by name, username, phone, email, or role..."
            style="max-width:460px;"
          />
          ${this.isAdmin() ? `
            <div style="display:flex; gap:10px; flex-wrap:wrap;">
              <button type="button" class="btn btn-outline" onclick="App.showDatabaseConfigModal()">
                Configure Database (PostgreSQL)
              </button>
              <button type="button" class="btn btn-primary" onclick="App.showAdminCredentialsModal()">
                Change Admin Username &amp; Password
              </button>
            </div>
          ` : ""}
        </div>
        <div id="users-customers-tables"></div>
      `;

      document.getElementById("directory-search-input").addEventListener("input", (e) => {
        this._directoryState.search = String(e.target.value || "").trim().toLowerCase();
        this.renderUsersCustomersTables();
      });

      this.renderUsersCustomersTables();
    } catch (err) {
      container.innerHTML = `<div style="color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  renderUsersCustomersTables() {
    const wrap = document.getElementById("users-customers-tables");
    if (!wrap || !this._directoryState) return;

    const q = this._directoryState.search;
    const filteredUsers = this._directoryState.users.filter((u) => {
      if (!q) return true;
      return [u.full_name, u.username, u.email, u.phone, u.role]
        .some((v) => String(v || "").toLowerCase().includes(q));
    });

    const filteredCustomers = this._directoryState.customers.filter((c) => {
      if (!q) return true;
      return [c.name, c.phone, c.email, c.customer_type, c.id_proof_type, c.id_proof_number, c.gstin]
        .some((v) => String(v || "").toLowerCase().includes(q));
    });

    wrap.innerHTML = `
      <div class="card" style="margin-bottom:24px;">
        <div class="card-header">
          <span class="card-title">Staff Users (${filteredUsers.length})</span>
        </div>
        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th>Full Name</th>
                <th>Username</th>
                <th>Role</th>
                <th>Email</th>
                <th>Phone</th>
                <th>Status</th>
                <th style="text-align:right;">Actions</th>
              </tr>
            </thead>
            <tbody>
              ${filteredUsers.length ? filteredUsers.map((u) => {
                const isSelf = this.currentUser && this.currentUser.user_id === u.id;
                return `
                <tr>
                  <td><b>${this.escapeHtml(u.full_name)}</b></td>
                  <td>${this.escapeHtml(u.username)}</td>
                  <td><span class="badge badge-info">${this.escapeHtml(String(u.role || "").toUpperCase())}</span></td>
                  <td>${this.escapeHtml(u.email)}</td>
                  <td>${this.escapeHtml(u.phone || "-")}</td>
                  <td>
                    <span class="badge ${u.is_active ? "badge-success" : "badge-danger"}">
                      ${u.is_active ? "ACTIVE" : "INACTIVE"}
                    </span>
                  </td>
                  <td style="text-align:right; white-space:nowrap;">
                    <button type="button" class="btn btn-danger-outline btn-sm" onclick="App.removeUser('${this.escapeHtml(u.id)}')" ${isSelf ? "disabled title='Cannot remove your own active account'" : ""}>Remove</button>
                  </td>
                </tr>
              `;
              }).join("") : `<tr><td colspan="7" style="text-align:center; color:var(--text-muted);">No matching staff users found.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>

      <div class="card">
        <div class="card-header">
          <span class="card-title">Customers (${filteredCustomers.length})</span>
        </div>
        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th>Name</th>
                <th>Phone</th>
                <th>Email</th>
                <th>Type</th>
                <th>ID Proof</th>
                <th>GSTIN</th>
                <th>Outstanding Balance</th>
                <th style="text-align:right;">Actions</th>
              </tr>
            </thead>
            <tbody>
              ${filteredCustomers.length ? filteredCustomers.map((c) => `
                <tr>
                  <td><b>${this.escapeHtml(c.name)}</b></td>
                  <td>${this.escapeHtml(c.phone)}</td>
                  <td>${this.escapeHtml(c.email || "-")}</td>
                  <td><span class="badge badge-secondary">${this.escapeHtml(String(c.customer_type || "regular").toUpperCase())}</span></td>
                  <td>${c.id_proof_type ? `${this.escapeHtml(c.id_proof_type)}: ${this.escapeHtml(c.id_proof_number || "")}` : "-"}</td>
                  <td>${this.escapeHtml(c.gstin || "-")}</td>
                  <td><b>${this.formatPaise(c.outstanding_balance_paise || 0)}</b></td>
                  <td style="text-align:right; white-space:nowrap;">
                    <button type="button" class="btn btn-danger-outline btn-sm" onclick="App.removeCustomer('${this.escapeHtml(c.id)}')">Remove</button>
                  </td>
                </tr>
              `).join("") : `<tr><td colspan="8" style="text-align:center; color:var(--text-muted);">No matching customers found.</td></tr>`}
            </tbody>
          </table>
        </div>
      </div>
    `;
  },

  showEditUserModal(userId) {
    const user = (this._directoryState?.users || []).find((u) => u.id === userId);
    if (!user) {
      this.showToast("Staff user not found.", "warning");
      return;
    }
    const roleVal = String(user.role || "waiter").toLowerCase();
    this.openModal(`
      <div class="modal-header">
        <h3>Edit Staff User</h3>
        <button class="modal-close" onclick="App.closeModal()">&times;</button>
      </div>
      <form id="edit-user-form" style="padding:20px;">
        <div class="auth-grid-2">
          <div class="form-group">
            <label class="form-label" for="eu-fullname">Full Name *</label>
            <input type="text" id="eu-fullname" class="form-control" value="${this.escapeHtml(user.full_name || "")}" required />
          </div>
          <div class="form-group">
            <label class="form-label" for="eu-username">Username *</label>
            <input type="text" id="eu-username" class="form-control" value="${this.escapeHtml(user.username || "")}" required />
          </div>
        </div>
        <div class="auth-grid-2">
          <div class="form-group">
            <label class="form-label" for="eu-email">Email *</label>
            <input type="email" id="eu-email" class="form-control" value="${this.escapeHtml(user.email || "")}" required />
          </div>
          <div class="form-group">
            <label class="form-label" for="eu-phone">Phone</label>
            <input type="text" id="eu-phone" class="form-control" value="${this.escapeHtml(user.phone || "")}" />
          </div>
        </div>
        <div class="auth-grid-2">
          <div class="form-group">
            <label class="form-label" for="eu-role">Role *</label>
            <select id="eu-role" class="form-control">
              <option value="admin" ${roleVal === "admin" ? "selected" : ""}>Admin</option>
              <option value="cashier" ${roleVal === "cashier" ? "selected" : ""}>Cashier</option>
              <option value="waiter" ${roleVal === "waiter" ? "selected" : ""}>Waiter</option>
              <option value="chef" ${roleVal === "chef" ? "selected" : ""}>Chef</option>
            </select>
          </div>
          <div class="form-group">
            <label class="form-label" for="eu-status">Status *</label>
            <select id="eu-status" class="form-control">
              <option value="true" ${user.is_active ? "selected" : ""}>ACTIVE</option>
              <option value="false" ${!user.is_active ? "selected" : ""}>INACTIVE</option>
            </select>
          </div>
        </div>
        <div class="form-group">
          <label class="form-label" for="eu-password">New Password (Optional)</label>
          <input type="password" id="eu-password" class="form-control" placeholder="Leave blank to keep current password" />
        </div>
        <div style="display:flex; justify-content:flex-end; gap:10px; margin-top:16px;">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" id="eu-submit-btn" class="btn btn-primary">Save Changes</button>
        </div>
      </form>
    `);

    document.getElementById("edit-user-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("eu-submit-btn");
      btn.disabled = true;
      btn.textContent = "Saving...";
      try {
        await ApiClient.updateUser(userId, {
          full_name: document.getElementById("eu-fullname").value.trim(),
          username: document.getElementById("eu-username").value.trim(),
          email: document.getElementById("eu-email").value.trim(),
          phone: document.getElementById("eu-phone").value.trim() || null,
          role: document.getElementById("eu-role").value,
          is_active: document.getElementById("eu-status").value === "true",
          password: document.getElementById("eu-password").value.trim() || null
        });
        this.showToast("Staff user updated successfully.", "success");
        this.closeModal();
        this.renderUsersCustomersView();
      } catch (err) {
        this.showToast(err.message || "Failed to update staff user.", "danger");
        btn.disabled = false;
        btn.textContent = "Save Changes";
      }
    });
  },

  async removeUser(userId) {
    const user = (this._directoryState?.users || []).find((u) => u.id === userId);
    if (!user) return;
    if (!window.confirm(`Remove staff user "${user.full_name}" (${user.username})?`)) return;
    try {
      const res = await ApiClient.deleteUser(userId);
      this.showToast(res.message || "Staff user removed.", "info");
      this.renderUsersCustomersView();
    } catch (err) {
      this.showToast(err.message || "Could not remove staff user.", "danger");
    }
  },

  showEditCustomerModal(customerId) {
    const cust = (this._directoryState?.customers || []).find((c) => c.id === customerId);
    if (!cust) {
      this.showToast("Customer not found.", "warning");
      return;
    }
    const cType = String(cust.customer_type || "regular").toLowerCase();
    this.openModal(`
      <div class="modal-header">
        <h3>Edit Customer</h3>
        <button class="modal-close" onclick="App.closeModal()">&times;</button>
      </div>
      <form id="edit-customer-form" style="padding:20px;">
        <div class="auth-grid-2">
          <div class="form-group">
            <label class="form-label" for="ec-name">Name *</label>
            <input type="text" id="ec-name" class="form-control" value="${this.escapeHtml(cust.name || "")}" required />
          </div>
          <div class="form-group">
            <label class="form-label" for="ec-phone">Phone *</label>
            <input type="text" id="ec-phone" class="form-control" value="${this.escapeHtml(cust.phone || "")}" required />
          </div>
        </div>
        <div class="auth-grid-2">
          <div class="form-group">
            <label class="form-label" for="ec-email">Email</label>
            <input type="email" id="ec-email" class="form-control" value="${this.escapeHtml(cust.email || "")}" />
          </div>
          <div class="form-group">
            <label class="form-label" for="ec-type">Customer Type</label>
            <select id="ec-type" class="form-control">
              <option value="regular" ${cType === "regular" ? "selected" : ""}>REGULAR</option>
              <option value="corporate" ${cType === "corporate" ? "selected" : ""}>CORPORATE</option>
              <option value="vip" ${cType === "vip" ? "selected" : ""}>VIP</option>
            </select>
          </div>
        </div>
        <div class="auth-grid-2">
          <div class="form-group">
            <label class="form-label" for="ec-id-type">ID Proof Type</label>
            <input type="text" id="ec-id-type" class="form-control" value="${this.escapeHtml(cust.id_proof_type || "")}" placeholder="Aadhaar / Passport" />
          </div>
          <div class="form-group">
            <label class="form-label" for="ec-id-num">ID Proof Number</label>
            <input type="text" id="ec-id-num" class="form-control" value="${this.escapeHtml(cust.id_proof_number || "")}" />
          </div>
        </div>
        <div class="form-group">
          <label class="form-label" for="ec-gstin">GSTIN</label>
          <input type="text" id="ec-gstin" class="form-control" value="${this.escapeHtml(cust.gstin || "")}" />
        </div>
        <div style="display:flex; justify-content:flex-end; gap:10px; margin-top:16px;">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" id="ec-submit-btn" class="btn btn-primary">Save Changes</button>
        </div>
      </form>
    `);

    document.getElementById("edit-customer-form")?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("ec-submit-btn");
      btn.disabled = true;
      btn.textContent = "Saving...";
      try {
        await ApiClient.updateCustomer(customerId, {
          name: document.getElementById("ec-name").value.trim(),
          phone: document.getElementById("ec-phone").value.trim(),
          email: document.getElementById("ec-email").value.trim() || null,
          customer_type: document.getElementById("ec-type").value,
          id_proof_type: document.getElementById("ec-id-type").value.trim() || null,
          id_proof_number: document.getElementById("ec-id-num").value.trim() || null,
          gstin: document.getElementById("ec-gstin").value.trim() || null
        });
        this.showToast("Customer updated successfully.", "success");
        this.closeModal();
        this.renderUsersCustomersView();
      } catch (err) {
        this.showToast(err.message || "Failed to update customer.", "danger");
        btn.disabled = false;
        btn.textContent = "Save Changes";
      }
    });
  },

  async removeCustomer(customerId) {
    const cust = (this._directoryState?.customers || []).find((c) => c.id === customerId);
    if (!cust) return;
    if (!window.confirm(`Remove customer "${cust.name}"?`)) return;
    try {
      const res = await ApiClient.deleteCustomer(customerId);
      this.showToast(res.message || "Customer removed.", "info");
      this.renderUsersCustomersView();
    } catch (err) {
      this.showToast(err.message || "Could not remove customer.", "danger");
    }
  },

  // MODAL HANDLERS
  renderBillBreakdownHtml(preview) {
    const taxRates = [...new Set((preview.items || []).map((i) => Number(i.tax_rate_percent || 0)).filter((r) => r > 0))];
    const halfRateLabel = taxRates.length === 1 ? ` (${taxRates[0] / 2}%)` : "";

    return `
      <div style="margin-bottom:14px; font-size:13px; color:var(--text-muted); display:flex; justify-content:space-between; flex-wrap:wrap; gap:8px;">
        <span>Guest: <b style="color:var(--primary);">${this.escapeHtml(preview.customer_name || "Guest")}</b> (${this.escapeHtml(preview.customer_phone || "Walk-in")})</span>
        <span>${preview.room_number ? `Room ${this.escapeHtml(preview.room_number)}` : (preview.table_number ? `Table ${this.escapeHtml(preview.table_number)}` : "")}</span>
      </div>

      <div class="table-responsive" style="margin-bottom:16px;">
        <table class="data-table">
          <thead>
            <tr>
              <th>Description</th>
              <th>Qty</th>
              <th>Rate</th>
              <th>GST</th>
              <th>Total</th>
            </tr>
          </thead>
          <tbody>
            ${(preview.items || []).map((i) => `
              <tr>
                <td>${this.escapeHtml(i.description)}</td>
                <td>${i.quantity}</td>
                <td>${this.formatPaise(i.unit_price_paise)}</td>
                <td>${this.formatPaise(i.tax_paise)}</td>
                <td><b>${this.formatPaise(i.total_paise)}</b></td>
              </tr>
            `).join("")}
          </tbody>
        </table>
      </div>

      <div style="background:#F8FAFC; padding:14px 16px; border-radius:8px; display:flex; flex-direction:column; gap:6px; font-size:13px; margin-bottom:16px;">
        <div style="display:flex; justify-content:space-between;">
          <span>Subtotal:</span>
          <b>${this.formatPaise(preview.subtotal_paise)}</b>
        </div>
        <div style="display:flex; justify-content:space-between;">
          <span>CGST${halfRateLabel}:</span>
          <span>${this.formatPaise(preview.cgst_paise)}</span>
        </div>
        <div style="display:flex; justify-content:space-between;">
          <span>SGST${halfRateLabel}:</span>
          <span>${this.formatPaise(preview.sgst_paise)}</span>
        </div>
        ${preview.advance_paid_paise > 0 ? `
          <div style="display:flex; justify-content:space-between; color:var(--success);">
            <span>Advance Deposit Paid:</span>
            <b>-${this.formatPaise(preview.advance_paid_paise)}</b>
          </div>
        ` : ""}
        <div style="display:flex; justify-content:space-between; font-size:16px; margin-top:6px; padding-top:8px; border-top:1px solid #E2E8F0; color:var(--primary);">
          <b>Net Payable Balance:</b>
          <b id="folio-net-payable" style="color:var(--danger);">${this.formatPaise(preview.net_payable_paise)}</b>
        </div>
      </div>
    `;
  },

  async showCheckOutModal(roomBookingId) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Preparing guest checkout bill...</div>`;

    try {
      const params = { room_booking_id: roomBookingId };
      const preview = await ApiClient.getBillingPreview(params);
      this._pendingFolio = { params, preview };
      this.openInvoiceSettlementModal({ checkoutMode: true });
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async showFolioModal(params) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Compiling live combined folio...</div>`;

    try {
      const preview = await ApiClient.getBillingPreview(params);
      this._pendingFolio = { params, preview };
      const isRoomFolio = Boolean(params.room_booking_id);
      const canSettle = true;

      container.innerHTML = `
        <div class="modal-header">
          <b style="font-size:18px;">${isRoomFolio ? "Room Stay & Folio Summary" : "Billing Folio Summary"}: ${preview.room_number ? "Room " + this.escapeHtml(preview.room_number) : "Table " + this.escapeHtml(preview.table_number || "")}</b>
          <button style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <div class="modal-body">
          ${this.renderBillBreakdownHtml(preview)}
        </div>
        <div class="modal-footer">
          <button class="btn btn-outline" onclick="App.closeModal()">Close</button>
          ${isRoomFolio ? `
            <button class="btn btn-outline" onclick="App.showRoomChargeModal('${this.escapeHtml(params.room_booking_id)}')">+ Add Room Charge</button>
            ${!this.isCashier() ? `<button class="btn btn-primary" onclick="App.showTransferRoomModal('${this.escapeHtml(params.room_booking_id)}')">Transfer Room</button>` : ""}
          ` : ""}
          ${canSettle ? `
            <button class="btn btn-accent" onclick="App.openInvoiceSettlementModal({ checkoutMode: ${isRoomFolio ? "true" : "false"} })">${isRoomFolio ? "Check Out &amp; Pay" : "Generate Invoice &amp; Pay"}</button>
          ` : ""}
        </div>
      `;
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  openInvoiceSettlementModal(options = {}) {
    if (!this._pendingFolio) return;
    const { params, preview } = this._pendingFolio;
    const isRoomCheckout = Boolean(options.checkoutMode || params.room_booking_id);
    const container = document.getElementById("modal-container");
    const baseNetPaise = Math.max(0, Number(preview.net_payable_paise || 0));

    container.innerHTML = `
      <div class="modal-header">
        <b>${isRoomCheckout ? "Guest Check-Out: Bill &amp; Payment" : "Settle Invoice &amp; Record Payment"}</b>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="invoice-settlement-form">
        <div class="modal-body">
          ${this.renderBillBreakdownHtml(preview)}

          <div class="auth-grid-2">
            <div class="form-group">
              <label class="form-label" for="inv-discount">Discount (₹)</label>
              <input type="number" id="inv-discount" class="form-control" min="0" max="${(baseNetPaise / 100).toFixed(2)}" step="0.01" value="0" />
            </div>
            <div class="form-group">
              <label class="form-label" for="inv-discount-reason">Discount Reason (Optional)</label>
              <input type="text" id="inv-discount-reason" class="form-control" placeholder="e.g. Corporate / Loyalty" />
            </div>
          </div>

          <div class="auth-grid-2">
            <div class="form-group">
              <label class="form-label" for="inv-pay-method">Payment Method</label>
              <select id="inv-pay-method" class="form-control" ${baseNetPaise > 0 ? "required" : ""}>
                <option value="" ${baseNetPaise > 0 ? "selected" : ""} disabled>-- Select Payment Method --</option>
                <option value="cash" ${baseNetPaise === 0 ? "selected" : ""}>Cash</option>
                <option value="upi">UPI</option>
                <option value="card_credit">Credit Card</option>
                <option value="card_debit">Debit Card</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label" for="inv-pay-amount">Amount Collected (₹)</label>
              <input type="number" id="inv-pay-amount" class="form-control" min="0" step="0.01" value="${(baseNetPaise / 100).toFixed(2)}" required />
            </div>
          </div>

          <div class="form-group" style="margin-bottom:${isRoomCheckout ? "14px" : "0"};">
            <label class="form-label" for="inv-pay-ref">Transaction Reference (Optional)</label>
            <input type="text" id="inv-pay-ref" class="form-control" placeholder="e.g. UPI/TXN/12345" />
          </div>

          <div id="inv-upi-qr-box" style="display:none; margin-top:14px;"></div>

          ${isRoomCheckout ? `
            <div class="form-group" style="margin-bottom:0;">
              <label class="form-label" for="inv-room-status">Room Status After Check-Out</label>
              <select id="inv-room-status" class="form-control">
                <option value="cleaning">Housekeeping / Cleaning</option>
                <option value="available">Available (Ready for Check-In)</option>
              </select>
            </div>
          ` : ""}
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.showFolioModal(App._pendingFolio.params)">${isRoomCheckout ? "View Room Actions" : "Back"}</button>
          <button type="submit" id="inv-confirm-btn" class="btn btn-accent">${isRoomCheckout ? "Confirm Check-Out &amp; Payment" : "Confirm Invoice &amp; Payment"}</button>
        </div>
      </form>
    `;

    const discountInput = document.getElementById("inv-discount");
    const payAmountInput = document.getElementById("inv-pay-amount");
    const payMethodSelect = document.getElementById("inv-pay-method");
    const netPayableEl = document.getElementById("folio-net-payable");

    const syncPaymentRequirement = () => {
      const amountPaise = Math.max(0, Math.round(parseFloat(payAmountInput.value || "0") * 100));
      payMethodSelect.required = amountPaise > 0;
    };

    const upiPanel = this.bindUpiQrPanel({
      methodSelect: payMethodSelect,
      amountInput: payAmountInput,
      containerEl: document.getElementById("inv-upi-qr-box"),
      submitBtn: document.getElementById("inv-confirm-btn"),
      note: isRoomCheckout
        ? `Room ${preview.room_number || ""} Bill`.trim()
        : (preview.table_number ? `Table ${preview.table_number} Bill` : "Hotel Bill Payment")
    });

    discountInput.addEventListener("input", () => {
      const discPaise = Math.max(0, Math.round(parseFloat(discountInput.value || "0") * 100));
      const duePaise = Math.max(0, baseNetPaise - discPaise);
      payAmountInput.value = (duePaise / 100).toFixed(2);
      if (netPayableEl) netPayableEl.textContent = this.formatPaise(duePaise);
      syncPaymentRequirement();
      upiPanel.refresh();
    });
    payAmountInput.addEventListener("input", syncPaymentRequirement);

    document.getElementById("invoice-settlement-form").addEventListener("submit", async (e) => {
      e.preventDefault();
      const payAmountPaise = Math.max(0, Math.round(parseFloat(payAmountInput.value || "0") * 100));
      const paymentMethod = payMethodSelect.value;
      if (payAmountPaise > 0 && !paymentMethod) {
        this.showToast("Please select a payment method to complete check-out.", "warning");
        payMethodSelect.focus();
        return;
      }
      if (!upiPanel.isConfirmed()) {
        this.showToast(
          paymentMethod === "upi"
            ? "Please wait for the customer to scan and pay via UPI before generating the bill."
            : "Please swipe the card on the POS machine and confirm payment before generating the bill.",
          "warning"
        );
        return;
      }

      const confirmBtn = document.getElementById("inv-confirm-btn");
      confirmBtn.disabled = true;
      confirmBtn.textContent = "Processing...";

      const discountPaise = Math.max(0, Math.round(parseFloat(discountInput.value || "0") * 100));
      const discountReason = document.getElementById("inv-discount-reason").value.trim() || null;
      const txRef = document.getElementById("inv-pay-ref").value.trim() || upiPanel.getCardRef() || null;
      const roomStatusAfterCheckout = isRoomCheckout
        ? (document.getElementById("inv-room-status")?.value || "cleaning")
        : undefined;

      await this.finalizeInvoice({
        ...params,
        discount_paise: discountPaise,
        discount_reason: discountReason,
        ...(isRoomCheckout ? { room_status_after_checkout: roomStatusAfterCheckout } : {}),
        _payment: payAmountPaise > 0 ? {
          payment_method: paymentMethod,
          amount_paise: payAmountPaise,
          transaction_reference: txRef
        } : null
      }, {
        checkoutMode: isRoomCheckout,
        checkoutRoom: isRoomCheckout ? {
          id: preview.room_id,
          number: preview.room_number,
          status: roomStatusAfterCheckout
        } : null,
        restaurantTable: !isRoomCheckout && (preview.table_id || preview.table_number) ? {
          id: preview.table_id || null,
          number: preview.table_number || ""
        } : null
      });
    });
  },

  bindUpiQrPanel({ methodSelect, amountInput, containerEl, submitBtn = null, note = "Bill Payment" }) {
    if (!methodSelect || !amountInput || !containerEl) {
      return { refresh: () => {}, isConfirmed: () => true, getCardRef: () => null };
    }
    let timer = null;
    let reqSeq = 0;
    let upiConfirmed = false;
    let cardConfirmed = false;
    let cardLast4Digits = "";
    let cardPosRef = "";
    let cardSwipePending = false;

    const isCardMethod = (m) => m === "card_credit" || m === "card_debit";

    const syncSubmitState = () => {
      const amount = parseFloat(amountInput.value || "0");
      const active = Number.isFinite(amount) && amount > 0;
      const method = methodSelect.value;

      if (method === "upi" && active) {
        if (submitBtn) submitBtn.disabled = !upiConfirmed;
        const badgeEl = containerEl.querySelector("#upi-status-badge");
        if (badgeEl) {
          if (upiConfirmed) {
            badgeEl.textContent = "UPI Payment Confirmed — Ready to Generate Bill";
            badgeEl.style.background = "#DCFCE7";
            badgeEl.style.color = "#166534";
          } else {
            badgeEl.textContent = "Waiting for customer to scan & pay...";
            badgeEl.style.background = "#FEF3C7";
            badgeEl.style.color = "#92400E";
          }
        }
      } else if (isCardMethod(method) && active) {
        const ready = cardConfirmed;
        if (submitBtn) submitBtn.disabled = !ready;
        const badgeEl = containerEl.querySelector("#card-status-badge");
        if (badgeEl) {
          if (cardSwipePending) {
            badgeEl.textContent = "Waiting for customer to swipe/tap card on machine...";
            badgeEl.style.background = "#DBEAFE";
            badgeEl.style.color = "#1D4ED8";
          } else if (ready) {
            badgeEl.textContent = "Card Swipe Successful — Ready to Generate Bill";
            badgeEl.style.background = "#DCFCE7";
            badgeEl.style.color = "#166534";
          } else {
            badgeEl.textContent = "Waiting for card swipe on POS machine...";
            badgeEl.style.background = "#FEF3C7";
            badgeEl.style.color = "#92400E";
          }
        }
      } else {
        if (submitBtn) submitBtn.disabled = false;
      }
    };

    const renderCardPanel = (amount) => {
      const label = methodSelect.value === "card_credit" ? "Credit Card" : "Debit Card";
      containerEl.style.display = "block";
      containerEl.innerHTML = `
        <div style="padding:14px; border:1px solid #CBD5E1; border-radius:10px; background:#F8FAFC;">
          <div style="display:flex; justify-content:space-between; align-items:center; gap:8px; flex-wrap:wrap; margin-bottom:10px;">
            <span style="font-weight:700; font-size:13px; color:var(--primary);">${label} Swipe Machine · ₹${amount.toFixed(2)}</span>
            <span id="card-status-badge" style="padding:3px 9px; border-radius:999px; font-size:11px; font-weight:600; background:#FEF3C7; color:#92400E;">
              Waiting for card swipe on POS machine...
            </span>
          </div>
          <div style="display:flex; gap:8px; align-items:center; margin-bottom:10px;">
            <button type="button" id="card-swipe-btn" class="btn btn-primary btn-sm" style="flex:1;">
              Swipe / Tap Card on Machine (₹${amount.toFixed(2)})
            </button>
          </div>
          <div style="display:grid; grid-template-columns:1fr 1.5fr; gap:10px; margin-bottom:10px;">
            <div class="form-group" style="margin-bottom:0;">
              <label class="form-label" for="pay-card-last4" style="font-size:12px;">Card Last 4 (Optional)</label>
              <input type="text" id="pay-card-last4" class="form-control" inputmode="numeric" maxlength="4" placeholder="1234" autocomplete="off" />
            </div>
            <div class="form-group" style="margin-bottom:0;">
              <label class="form-label" for="pay-card-ref" style="font-size:12px;">POS Approval / RRN Ref</label>
              <input type="text" id="pay-card-ref" class="form-control" maxlength="40" placeholder="Auto or from POS slip" autocomplete="off" />
            </div>
          </div>
          <label style="display:flex; align-items:center; gap:8px; padding:9px 10px; border-radius:8px; background:#FFFFFF; border:1px solid #CBD5E1; cursor:pointer; font-size:13px; font-weight:600; color:var(--primary);">
            <input type="checkbox" id="card-paid-confirm-chk" style="width:16px; height:16px; cursor:pointer;" />
            <span>Card swipe payment of ₹${amount.toFixed(2)} successful</span>
          </label>
        </div>
      `;

      const swipeBtn = containerEl.querySelector("#card-swipe-btn");
      const last4Input = containerEl.querySelector("#pay-card-last4");
      const refInput = containerEl.querySelector("#pay-card-ref");
      const paidChk = containerEl.querySelector("#card-paid-confirm-chk");

      if (last4Input) {
        last4Input.addEventListener("input", () => {
          const digits = last4Input.value.replace(/\D/g, "").slice(0, 4);
          cardLast4Digits = digits;
          last4Input.value = digits;
        });
      }
      if (refInput) {
        refInput.addEventListener("input", () => {
          cardPosRef = refInput.value.trim();
        });
      }
      if (paidChk) {
        paidChk.addEventListener("change", () => {
          cardConfirmed = paidChk.checked;
          if (cardConfirmed && !cardPosRef) {
            cardPosRef = `POS-${String(Date.now()).slice(-6)}`;
            if (refInput) refInput.value = cardPosRef;
          }
          syncSubmitState();
        });
      }
      if (swipeBtn) {
        swipeBtn.addEventListener("click", () => {
          cardSwipePending = true;
          swipeBtn.disabled = true;
          swipeBtn.textContent = "Waiting for Card Swipe...";
          syncSubmitState();
          setTimeout(() => {
            if (!containerEl.contains(swipeBtn)) return;
            cardSwipePending = false;
            cardConfirmed = true;
            if (!cardPosRef) {
              cardPosRef = `POS-${String(Date.now()).slice(-6)}`;
              if (refInput) refInput.value = cardPosRef;
            }
            if (paidChk) paidChk.checked = true;
            swipeBtn.disabled = false;
            swipeBtn.textContent = "Re-Swipe Card on Machine";
            syncSubmitState();
            this.showToast(`Card swipe approved (${cardPosRef}). Ready to generate & store bill.`, "success");
          }, 900);
        });
      }
      syncSubmitState();
    };

    const renderQr = async () => {
      upiConfirmed = false;
      cardConfirmed = false;
      cardSwipePending = false;
      cardLast4Digits = "";
      cardPosRef = "";
      const method = methodSelect.value;

      if (method !== "upi" && !isCardMethod(method)) {
        containerEl.style.display = "none";
        containerEl.innerHTML = "";
        syncSubmitState();
        return;
      }

      const amount = parseFloat(amountInput.value || "0");
      containerEl.style.display = "block";
      if (!Number.isFinite(amount) || amount <= 0) {
        containerEl.innerHTML = `
          <div style="padding:14px; border:1px dashed #CBD5E1; border-radius:10px; background:#F8FAFC; text-align:center; color:var(--text-muted); font-size:13px;">
            Enter an amount greater than ₹0.00 to continue.
          </div>
        `;
        syncSubmitState();
        return;
      }

      if (isCardMethod(method)) {
        renderCardPanel(amount);
        return;
      }

      syncSubmitState();
      const seq = ++reqSeq;
      containerEl.innerHTML = `
        <div style="padding:16px; border:1px solid #CBD5E1; border-radius:10px; background:#F8FAFC; text-align:center; color:var(--text-muted); font-size:13px;">
          Generating UPI QR for ₹${amount.toFixed(2)}...
        </div>
      `;

      try {
        const data = await ApiClient.getUpiQr({
          amount: amount.toFixed(2),
          note
        });
        if (seq !== reqSeq || methodSelect.value !== "upi") return;

        containerEl.innerHTML = `
          <div style="padding:16px; border:1px solid #CBD5E1; border-radius:10px; background:#F8FAFC; text-align:center;">
            <div style="font-weight:700; font-size:14px; color:var(--primary); margin-bottom:4px;">Scan &amp; Pay via any UPI App</div>
            <div style="font-size:18px; font-weight:800; color:#DC2626; margin-bottom:8px;">₹${this.escapeHtml(data.amount)}</div>
            <div id="upi-status-badge" style="display:inline-block; padding:4px 10px; border-radius:999px; font-size:12px; font-weight:600; margin-bottom:10px; background:#FEF3C7; color:#92400E;">
              Waiting for customer to scan &amp; pay...
            </div>
            <div>
              <div style="display:inline-block; padding:10px; background:#FFFFFF; border:1px solid #E2E8F0; border-radius:10px;">
                ${data.svg}
              </div>
            </div>
            <div style="margin-top:10px; font-size:12px; color:var(--text-muted);">
              UPI ID: <b style="color:var(--primary);">${this.escapeHtml(data.upi_id)}</b>
            </div>
            <label style="display:flex; align-items:center; justify-content:center; gap:8px; margin-top:12px; padding:10px; border-radius:8px; background:#FFFFFF; border:1px solid #CBD5E1; cursor:pointer; font-size:13px; font-weight:600; color:var(--primary);">
              <input type="checkbox" id="upi-paid-confirm-chk" style="width:16px; height:16px; cursor:pointer;" />
              <span>Customer has scanned &amp; paid ₹${this.escapeHtml(data.amount)}</span>
            </label>
          </div>
        `;

        const paidChk = containerEl.querySelector("#upi-paid-confirm-chk");
        if (paidChk) {
          paidChk.addEventListener("change", () => {
            upiConfirmed = paidChk.checked;
            syncSubmitState();
          });
        }
        syncSubmitState();
      } catch (err) {
        if (seq !== reqSeq) return;
        containerEl.innerHTML = `
          <div style="padding:12px; border:1px solid #FCA5A5; border-radius:10px; background:#FEF2F2; color:#B91C1C; font-size:12px; text-align:center;">
            Could not generate UPI QR: ${this.escapeHtml(err.message)}
          </div>
        `;
        syncSubmitState();
      }
    };

    const scheduleRender = (immediate = false) => {
      if (timer) clearTimeout(timer);
      if (immediate) {
        renderQr();
      } else {
        timer = setTimeout(renderQr, 150);
      }
    };

    methodSelect.addEventListener("change", () => scheduleRender(true));
    amountInput.addEventListener("input", () => scheduleRender(false));
    scheduleRender(true);
    return {
      refresh: () => scheduleRender(false),
      isConfirmed: () => {
        const amount = parseFloat(amountInput.value || "0");
        if (!Number.isFinite(amount) || amount <= 0) return true;
        if (methodSelect.value === "upi") return upiConfirmed;
        if (isCardMethod(methodSelect.value)) return cardConfirmed;
        return true;
      },
      getCardRef: () => {
        if (!isCardMethod(methodSelect.value) || !cardConfirmed) return null;
        const parts = [];
        if (cardLast4Digits.length === 4) parts.push(`CARD-****${cardLast4Digits}`);
        if (cardPosRef) parts.push(cardPosRef);
        return parts.length > 0 ? parts.join(" · ") : "POS-SWIPE";
      }
    };
  },

  async finalizeInvoice(params, options = {}) {
    try {
      const { _payment, ...invoicePayload } = params;
      let invoice = null;
      let alreadyGenerated = false;
      try {
        invoice = await ApiClient.createInvoice(invoicePayload);
      } catch (createErr) {
        if (!String(createErr?.message || "").toLowerCase().includes("already generated")) {
          throw createErr;
        }
        alreadyGenerated = true;
        const existingList = await ApiClient.getInvoices(
          invoicePayload.order_id ? { bill_type: "restaurant" } : invoicePayload.room_booking_id ? { bill_type: "room" } : {}
        );
        invoice = (Array.isArray(existingList) ? existingList : []).find((inv) =>
          (invoicePayload.order_id && inv.order_id === invoicePayload.order_id) ||
          (invoicePayload.room_booking_id && inv.room_booking_id === invoicePayload.room_booking_id)
        );
        if (!invoice) {
          throw createErr;
        }
      }

      const balanceDue = Number(invoice.balance_amount_paise ?? invoice.net_payable_paise ?? 0);
      if (_payment && _payment.amount_paise > 0 && balanceDue > 0) {
        const payAmount = Math.min(_payment.amount_paise, balanceDue);
        await ApiClient.recordPayment({
          invoice_id: invoice.id,
          payment_type: payAmount >= balanceDue ? "settlement" : "partial",
          payment_method: _payment.payment_method,
          amount_paise: payAmount,
          transaction_reference: _payment.transaction_reference
        });
      }
      this.showToast(
        options.checkoutMode
          ? `Guest checked out! Invoice ${invoice.invoice_number} settled.`
          : alreadyGenerated && balanceDue <= 0
            ? `Invoice ${invoice.invoice_number} was already settled.`
            : `Invoice ${invoice.invoice_number} settled!`,
        "success"
      );
      this.refreshBillRequestsBadge();

      // Show Thermal Receipt preview modal
      const receipt = await ApiClient.getThermalReceiptText(invoice.id);
      const showMarkRoomBtn = !this.isCashier() && options.checkoutMode && options.checkoutRoom?.id && options.checkoutRoom?.status !== "available";
      const tableId = options.restaurantTable?.id || invoice.table_id || null;
      const tableNumber = options.restaurantTable?.number || invoice.table_number || "";
      const showMarkTableBtn = !options.checkoutMode && Boolean(tableId);
      const container = document.getElementById("modal-container");
      container.innerHTML = `
        <div class="modal-header">
          <b>Thermal Receipt Preview (80mm)</b>
          <button style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <div class="modal-body" style="background:#F1F5F9; padding:20px; text-align:center;">
          <div class="receipt-paper">${this.escapeHtml(receipt.receipt_text)}</div>
        </div>
        <div class="modal-footer">
          <button class="btn btn-outline" onclick="App.closeModal()">Close</button>
          ${showMarkRoomBtn ? `
            <button type="button" id="receipt-mark-available-btn" class="btn btn-accent" onclick="App.markRoomAvailableFromCheckout('${this.escapeHtml(options.checkoutRoom.id)}', '${this.escapeHtml(options.checkoutRoom.number || "")}')">✓ Mark Room Available</button>
          ` : ""}
          ${showMarkTableBtn ? `
            <button type="button" id="receipt-mark-table-available-btn" class="btn btn-accent" onclick="App.markTableAvailableFromBilling('${this.escapeHtml(tableId)}', '${this.escapeHtml(tableNumber)}')">✓ Mark Table Available</button>
          ` : ""}
          <button class="btn btn-primary" onclick="window.print()">🖨️ Direct Print</button>
        </div>
      `;
      this.navigate(this.activeModule);
    } catch (err) {
      this.showToast(`Failed: ${err.message}`, "danger");
      const btn = document.getElementById("inv-confirm-btn");
      if (btn) {
        btn.disabled = false;
        btn.textContent = options.checkoutMode ? "Confirm Check-Out & Payment" : "Confirm Invoice & Payment";
      }
    }
  },

  async showCheckInModal(preSelectedRoomId = null) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Loading available rooms...</div>`;

    try {
      const rooms = await ApiClient.getRooms("available");
      const twoDaysLater = new Date();
      twoDaysLater.setDate(twoDaysLater.getDate() + 2);

      container.innerHTML = `
        <div class="modal-header">
          <b>New Guest Room Check-In</b>
          <button style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <form id="checkin-form">
          <div class="modal-body">
            ${rooms.length === 0 ? `
              <div class="auth-error" style="display:block;">No available rooms right now. Update a cleaned room or transfer an existing stay first.</div>
            ` : ""}
            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="chk-name">Guest Full Name</label>
                <input type="text" id="chk-name" class="form-control" required placeholder="Guest Name" />
              </div>
              <div class="form-group">
                <label class="form-label" for="chk-phone">Mobile Number</label>
                <input type="tel" id="chk-phone" class="form-control" required inputmode="numeric" maxlength="10" pattern="\\d{10}" title="Enter an exact 10-digit mobile number" placeholder="10-digit mobile" />
              </div>
            </div>

            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="chk-id-type">ID Proof Type</label>
                <select id="chk-id-type" class="form-control" required>
                  <option value="">Select ID Type</option>
                  <option value="Aadhaar">Aadhaar</option>
                  <option value="Passport">Passport</option>
                  <option value="Driving License">Driving License</option>
                  <option value="Voter ID">Voter ID</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label" for="chk-id-num">ID Proof Number</label>
                <input type="text" id="chk-id-num" class="form-control" required placeholder="ID Number" />
              </div>
            </div>

            <div class="form-group">
              <label class="form-label" for="chk-room">Select Room</label>
              <select id="chk-room" class="form-control" required ${rooms.length === 0 ? "disabled" : ""}>
                ${rooms.map((r) => `
                  <option value="${this.escapeHtml(r.id)}" ${r.id === preSelectedRoomId ? "selected" : ""}>
                    Room ${this.escapeHtml(r.room_number)} (${this.escapeHtml(r.category ? r.category.name : "Standard")} - ${this.formatPaise(r.category ? r.category.base_price_paise : 250000)}/night)
                  </option>
                `).join("")}
              </select>
            </div>

            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="chk-date">Expected Check-out Date</label>
                <input type="date" id="chk-date" class="form-control" required value="${twoDaysLater.toISOString().split("T")[0]}" />
              </div>
              <div class="form-group">
                <label class="form-label" for="chk-email">Email</label>
                <input type="email" id="chk-email" class="form-control" required placeholder="guest@example.com" />
              </div>
            </div>

            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="chk-adults">Adults</label>
                <input type="number" id="chk-adults" class="form-control" value="1" min="1" max="10" required />
              </div>
              <div class="form-group">
                <label class="form-label" for="chk-children">Children</label>
                <input type="number" id="chk-children" class="form-control" value="0" min="0" max="10" required />
              </div>
            </div>

            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="chk-male">Male</label>
                <input type="number" id="chk-male" class="form-control" value="0" min="0" max="20" required />
              </div>
              <div class="form-group">
                <label class="form-label" for="chk-female">Female</label>
                <input type="number" id="chk-female" class="form-control" value="0" min="0" max="20" required />
              </div>
            </div>

            <div class="auth-grid-2">
              <div class="form-group">
                <label class="form-label" for="chk-advance">Advance Deposit (₹)</label>
                <input type="number" id="chk-advance" class="form-control" value="1000" min="0" step="1" />
              </div>
              <div class="form-group">
                <label class="form-label" for="chk-pay-method">Payment Method</label>
                <select id="chk-pay-method" class="form-control">
                  <option value="cash">Cash</option>
                  <option value="upi">UPI</option>
                  <option value="card_credit">Credit Card</option>
                  <option value="card_debit">Debit Card</option>
                </select>
              </div>
            </div>

            <div id="chk-upi-qr-box" style="display:none; margin:12px 0;"></div>

            <div class="form-group" style="margin-bottom:0;">
              <label class="form-label" for="chk-requests">Special Requests (Optional)</label>
              <input type="text" id="chk-requests" class="form-control" placeholder="e.g. Early breakfast, extra pillows" />
            </div>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
            <button type="submit" id="chk-submit-btn" class="btn btn-primary" ${rooms.length === 0 ? "disabled" : ""}>Complete Check-in</button>
          </div>
        </form>
      `;

      const phoneInput = document.getElementById("chk-phone");
      const chkSubmitBtn = document.getElementById("chk-submit-btn");
      const chkUpiPanel = this.bindUpiQrPanel({
        methodSelect: document.getElementById("chk-pay-method"),
        amountInput: document.getElementById("chk-advance"),
        containerEl: document.getElementById("chk-upi-qr-box"),
        submitBtn: chkSubmitBtn,
        note: "Room Check-In Advance Deposit"
      });
      if (rooms.length === 0 && chkSubmitBtn) {
        chkSubmitBtn.disabled = true;
      }
      document.getElementById("chk-pay-method")?.addEventListener("change", () => {
        if (rooms.length === 0 && chkSubmitBtn) chkSubmitBtn.disabled = true;
      });
      document.getElementById("chk-advance")?.addEventListener("input", () => {
        if (rooms.length === 0 && chkSubmitBtn) chkSubmitBtn.disabled = true;
      });
      phoneInput.addEventListener("input", () => {
        const digitsOnly = String(phoneInput.value || "").replace(/\D/g, "").slice(0, 10);
        if (phoneInput.value !== digitsOnly) {
          phoneInput.value = digitsOnly;
        }
        if (typeof phoneInput.setCustomValidity === "function") {
          phoneInput.setCustomValidity("");
        }
      });

      document.getElementById("checkin-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const customerPhone = String(phoneInput.value || "").trim();
        if (!/^\d{10}$/.test(customerPhone)) {
          this.showToast("Mobile number must be exactly 10 digits.", "warning");
          phoneInput.focus();
          return;
        }
        const idTypeInput = document.getElementById("chk-id-type");
        const idNumInput = document.getElementById("chk-id-num");
        const emailInput = document.getElementById("chk-email");
        const customerIdProofType = String(idTypeInput.value || "").trim();
        const customerIdProofNumber = String(idNumInput.value || "").trim();
        const customerEmail = String(emailInput.value || "").trim();

        if (!customerIdProofType) {
          this.showToast("Please select an ID Proof Type.", "warning");
          idTypeInput.focus();
          return;
        }
        if (!customerIdProofNumber) {
          this.showToast("ID Proof Number is required.", "warning");
          idNumInput.focus();
          return;
        }
        if (!/^[^\s@]+@[^\s@]+\.[^\s@]+$/.test(customerEmail)) {
          this.showToast("Please enter a valid Email address.", "warning");
          emailInput.focus();
          return;
        }

        const payload = {
          customer_name: document.getElementById("chk-name").value.trim(),
          customer_phone: customerPhone,
          customer_email: customerEmail,
          customer_id_proof_type: customerIdProofType,
          customer_id_proof_number: customerIdProofNumber,
          room_id: document.getElementById("chk-room").value,
          expected_check_out_time: new Date(document.getElementById("chk-date").value).toISOString(),
          advance_paid_paise: Math.max(0, Math.round(parseFloat(document.getElementById("chk-advance").value || 0) * 100)),
          advance_payment_method: document.getElementById("chk-pay-method").value || "cash",
          adults_count: Math.max(1, parseInt(document.getElementById("chk-adults").value || "1", 10)),
          children_count: Math.max(0, parseInt(document.getElementById("chk-children").value || "0", 10)),
          male_count: Math.max(0, parseInt(document.getElementById("chk-male").value || "0", 10)),
          female_count: Math.max(0, parseInt(document.getElementById("chk-female").value || "0", 10)),
          special_requests: document.getElementById("chk-requests").value.trim() || null
        };

        try {
          await ApiClient.checkInGuest(payload);
          App.closeModal();
          App.showToast("Guest successfully checked in and room allocated!", "success");
          App.navigate(App.activeModule === "room-bookings" ? "room-bookings" : "rooms");
        } catch (err) {
          this.showToast(`Check-in failed: ${err.message}`, "danger");
        }
      });
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async showRoomStatusModal(roomId) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Loading room details...</div>`;

    try {
      const rooms = await ApiClient.getRooms();
      const room = rooms.find((r) => r.id === roomId);
      if (!room) {
        container.innerHTML = `<div style="padding:20px; color:var(--danger);">Room not found.</div>`;
        return;
      }

      const statuses = [
        { value: "available", label: "Available (Ready for Check-In)" },
        { value: "reserved", label: "Reserved" },
        { value: "cleaning", label: "Housekeeping / Cleaning" },
        { value: "maintenance", label: "Maintenance" }
      ];

      container.innerHTML = `
        <div class="modal-header">
          <b>Manage Room ${this.escapeHtml(room.room_number)} Status</b>
          <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <form id="room-status-form">
          <div class="modal-body">
            <div style="margin-bottom:14px; font-size:13px; color:var(--text-muted);">
              Floor ${room.floor} · ${this.escapeHtml(room.category?.name || "Standard")} · Current status: <b>${this.escapeHtml(this.getRoomStatusMeta(room.status).label)}</b>
            </div>
            <div class="form-group">
              <label class="form-label" for="rs-status">New Room Status</label>
              <select id="rs-status" class="form-control" required>
                ${statuses.map((s) => `
                  <option value="${s.value}" ${room.status === s.value ? "selected" : ""}>${s.label}</option>
                `).join("")}
              </select>
            </div>
            <div class="form-group" style="margin-bottom:0;">
              <label class="form-label" for="rs-notes">Housekeeping / Front Desk Notes</label>
              <textarea id="rs-notes" class="form-control" rows="2" placeholder="Optional notes about cleaning, maintenance, or reservation">${this.escapeHtml(room.notes || "")}</textarea>
            </div>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
            ${room.status !== "available" ? `
              <button type="button" class="btn btn-accent" onclick="App.closeModal(); App.quickMarkRoomAvailable('${this.escapeHtml(room.id)}', '${this.escapeHtml(room.room_number)}')">Mark Available Now</button>
            ` : ""}
            <button type="submit" class="btn btn-primary">Save Room Status</button>
          </div>
        </form>
      `;

      document.getElementById("room-status-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const status = document.getElementById("rs-status").value;
        const notes = document.getElementById("rs-notes").value.trim() || null;
        try {
          await ApiClient.updateRoomStatus(room.id, { status, notes });
          this.closeModal();
          this.showToast(`Room ${room.room_number} updated to ${this.getRoomStatusMeta(status).label}`, "success");
          this.navigate(this.activeModule);
        } catch (err) {
          this.showToast(err.message || "Failed to update room status", "danger");
        }
      });
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async showRoomChargeModal(bookingId) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Loading booking details...</div>`;

    try {
      const bookings = await ApiClient.getActiveBookings();
      const booking = bookings.find((b) => b.id === bookingId);
      if (!booking) {
        container.innerHTML = `<div style="padding:20px; color:var(--danger);">Active booking not found.</div>`;
        return;
      }

      container.innerHTML = `
        <div class="modal-header">
          <b>Add Room Charge — Room ${this.escapeHtml(booking.room?.room_number || "")}</b>
          <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <form id="room-charge-form">
          <div class="modal-body">
            <div style="margin-bottom:14px; font-size:13px; color:var(--text-muted);">
              Booking: <b>${this.escapeHtml(booking.booking_code)}</b> · Guest: <b>${this.escapeHtml(booking.customer?.name || "Guest")}</b>
            </div>
            <div class="form-group">
              <label class="form-label" for="rc-type">Charge Type</label>
              <select id="rc-type" class="form-control" required>
                <option value="extra_bed">Extra Bed</option>
                <option value="additional_guest">Additional Guest</option>
                <option value="laundry">Laundry</option>
                <option value="minibar">Minibar</option>
                <option value="early_checkin">Early Check-in</option>
                <option value="late_checkout">Late Check-out</option>
                <option value="other">Other Room Charge</option>
              </select>
            </div>
            <div class="form-group">
              <label class="form-label" for="rc-desc">Description</label>
              <input type="text" id="rc-desc" class="form-control" required placeholder="e.g. Extra rollaway bed for 1 night" />
            </div>
            <div class="auth-grid-2">
              <div class="form-group" style="margin-bottom:0;">
                <label class="form-label" for="rc-amount">Amount (₹)</label>
                <input type="number" id="rc-amount" class="form-control" required min="1" step="0.01" placeholder="500.00" />
              </div>
              <div class="form-group" style="margin-bottom:0;">
                <label class="form-label" for="rc-tax">Tax (₹)</label>
                <input type="number" id="rc-tax" class="form-control" value="0" min="0" step="0.01" />
              </div>
            </div>
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
            <button type="submit" class="btn btn-primary">Add Charge to Folio</button>
          </div>
        </form>
      `;

      document.getElementById("room-charge-form").addEventListener("submit", async (e) => {
        e.preventDefault();
        const amountRupees = parseFloat(document.getElementById("rc-amount").value || "0");
        const taxRupees = parseFloat(document.getElementById("rc-tax").value || "0");
        const payload = {
          charge_type: document.getElementById("rc-type").value,
          description: document.getElementById("rc-desc").value.trim(),
          amount_paise: Math.max(0, Math.round(amountRupees * 100)),
          tax_paise: Math.max(0, Math.round(taxRupees * 100))
        };

        try {
          await ApiClient.addRoomCharge(booking.id, payload);
          this.closeModal();
          this.showToast(`Added '${payload.description}' to Room ${booking.room?.room_number || ""}`, "success");
          this.navigate(this.activeModule);
        } catch (err) {
          this.showToast(err.message || "Failed to add room charge", "danger");
        }
      });
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  async showTransferRoomModal(bookingId) {
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `<div style="padding:40px; text-align:center;">Loading available rooms for transfer...</div>`;

    try {
      const [bookings, availableRooms] = await Promise.all([
        ApiClient.getActiveBookings(),
        ApiClient.getRooms("available")
      ]);
      const booking = bookings.find((b) => b.id === bookingId);
      if (!booking) {
        container.innerHTML = `<div style="padding:20px; color:var(--danger);">Active booking not found.</div>`;
        return;
      }

      container.innerHTML = `
        <div class="modal-header">
          <b>Transfer Room — ${this.escapeHtml(booking.booking_code)}</b>
          <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
        </div>
        <form id="transfer-room-form">
          <div class="modal-body">
            <div style="margin-bottom:14px; font-size:13px; color:var(--text-muted);">
              Guest: <b>${this.escapeHtml(booking.customer?.name || "Guest")}</b> · Current Room: <b>Room ${this.escapeHtml(booking.room?.room_number || "-")}</b>
            </div>
            ${availableRooms.length === 0 ? `
              <div class="auth-error" style="display:block;">No available rooms to transfer to right now.</div>
            ` : `
              <div class="form-group" style="margin-bottom:0;">
                <label class="form-label" for="tr-new-room">Select Target Available Room</label>
                <select id="tr-new-room" class="form-control" required>
                  ${availableRooms.map((r) => `
                    <option value="${this.escapeHtml(r.id)}">
                      Room ${this.escapeHtml(r.room_number)} (Floor ${r.floor} · ${this.escapeHtml(r.category?.name || "Standard")} - ${this.formatPaise(r.category ? r.category.base_price_paise : 250000)}/night)
                    </option>
                  `).join("")}
                </select>
                <div class="field-hint">Current Room ${this.escapeHtml(booking.room?.room_number || "")} will automatically be marked for Housekeeping.</div>
              </div>
            `}
          </div>
          <div class="modal-footer">
            <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
            <button type="submit" class="btn btn-primary" ${availableRooms.length === 0 ? "disabled" : ""}>Confirm Transfer</button>
          </div>
        </form>
      `;

      const form = document.getElementById("transfer-room-form");
      if (form && availableRooms.length > 0) {
        form.addEventListener("submit", async (e) => {
          e.preventDefault();
          const newRoomId = document.getElementById("tr-new-room").value;
          try {
            const res = await ApiClient.transferRoom(booking.id, newRoomId);
            this.closeModal();
            this.showToast(res.message || "Guest transferred to new room", "success");
            this.navigate(this.activeModule);
          } catch (err) {
            this.showToast(err.message || "Failed to transfer room", "danger");
          }
        });
      }
    } catch (err) {
      container.innerHTML = `<div style="padding:20px; color:var(--danger);">Error: ${this.escapeHtml(err.message)}</div>`;
    }
  },

  closeModal() {
    document.getElementById("main-modal").style.display = "none";
    const container = document.getElementById("modal-container");
    if (container) {
      container.style.maxWidth = "";
      container.style.width = "";
    }
  },

  _buildAdminCredentialsFieldsHtml(currentUsername, prefix = "admin") {
    return `
      <div style="margin-bottom:16px; padding:10px 14px; border-radius:var(--radius-sm); background:#F8FAFC; border:1px solid var(--border-color); font-size:13px; color:var(--text-muted);">
        Signed in as <b style="color:var(--primary);">${this.escapeHtml(currentUsername)}</b>. Enter your current password to update your username, password, or both.
      </div>
      <div class="form-group">
        <label class="form-label" for="${prefix}-current-password">Current Password</label>
        <div class="password-input-wrap">
          <input type="password" id="${prefix}-current-password" class="form-control" placeholder="Enter your current password" required autocomplete="current-password" />
          <button type="button" id="toggle-${prefix}-current-pwd" class="password-toggle-btn" aria-label="Show password">Show</button>
        </div>
      </div>
      <div class="form-group">
        <label class="form-label" for="${prefix}-new-username">New Username <span style="font-weight:400; color:var(--text-muted);">(optional)</span></label>
        <input type="text" id="${prefix}-new-username" class="form-control" placeholder="Current: ${this.escapeHtml(currentUsername)} (leave blank to keep)" autocomplete="username" />
      </div>
      <div class="form-group">
        <label class="form-label" for="${prefix}-new-password">New Password <span style="font-weight:400; color:var(--text-muted);">(optional)</span></label>
        <div class="password-input-wrap">
          <input type="password" id="${prefix}-new-password" class="form-control" placeholder="Leave blank to keep current password" autocomplete="new-password" />
          <button type="button" id="toggle-${prefix}-new-pwd" class="password-toggle-btn" aria-label="Show password">Show</button>
        </div>
        ${this.renderPasswordRulesHtml(`${prefix}-cred-rule`)}
      </div>
      <div class="form-group" style="margin-bottom:0;">
        <label class="form-label" for="${prefix}-confirm-password">Confirm New Password</label>
        <div class="password-input-wrap">
          <input type="password" id="${prefix}-confirm-password" class="form-control" placeholder="Re-enter new password" autocomplete="new-password" />
          <button type="button" id="toggle-${prefix}-confirm-pwd" class="password-toggle-btn" aria-label="Show password">Show</button>
        </div>
        <div id="${prefix}-confirm-hint" class="field-hint"></div>
      </div>
      <div id="${prefix}-credentials-error" class="auth-error" style="margin-top:12px; margin-bottom:0;"></div>
    `;
  },

  _bindAdminCredentialsForm(prefix = "admin", onSuccess = null) {
    this.bindPasswordToggle(`toggle-${prefix}-current-pwd`, `${prefix}-current-password`);
    this.bindPasswordToggle(`toggle-${prefix}-new-pwd`, `${prefix}-new-password`);
    this.bindPasswordToggle(`toggle-${prefix}-confirm-pwd`, `${prefix}-confirm-password`);
    const { updatePasswordChecklist, updateConfirmHint } = this.bindPasswordChecklist(
      `${prefix}-new-password`,
      `${prefix}-confirm-password`,
      `${prefix}-confirm-hint`,
      `${prefix}-cred-rule`
    );

    const form = document.getElementById(`${prefix}-credentials-form`);
    const errorEl = document.getElementById(`${prefix}-credentials-error`);
    const submitBtn = document.getElementById(`${prefix}-credentials-submit-btn`);

    const showErr = (msg) => {
      errorEl.textContent = msg;
      errorEl.style.display = msg ? "block" : "none";
    };

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      showErr("");

      const currentPassword = document.getElementById(`${prefix}-current-password`).value;
      const newUsername = document.getElementById(`${prefix}-new-username`).value.trim();
      const newPassword = document.getElementById(`${prefix}-new-password`).value;
      const confirmPassword = document.getElementById(`${prefix}-confirm-password`).value;

      if (!currentPassword) {
        showErr("Please enter your current password.");
        return;
      }

      if (!newUsername && !newPassword) {
        showErr("Please enter a new username, a new password, or both.");
        return;
      }

      if (newUsername && !/^[a-zA-Z0-9_.-]{3,50}$/.test(newUsername)) {
        showErr("Username must be 3-50 characters and contain only letters, numbers, '.', '-', or '_'.");
        return;
      }

      if (newPassword) {
        const rulesMet = updatePasswordChecklist(true);
        const matches = updateConfirmHint();
        if (!rulesMet) {
          showErr("Please satisfy all new password requirements.");
          return;
        }
        if (!matches || newPassword !== confirmPassword) {
          showErr("New passwords do not match.");
          return;
        }
      }

      submitBtn.disabled = true;
      submitBtn.textContent = "Saving...";
      try {
        const res = await ApiClient.updateAdminCredentials({
          current_password: currentPassword,
          new_username: newUsername || null,
          new_password: newPassword || null
        });
        ApiClient.setSession(res);
        this.currentUser = ApiClient.getUser();
        this.showToast(res.message || "Admin credentials updated successfully.", "success");
        if (onSuccess) onSuccess(res);
      } catch (err) {
        showErr(err.message || "Failed to update admin credentials.");
      } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = "Save Changes";
      }
    });
  },

  renderAdminCredentialsView() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can change admin credentials.", "warning");
      return;
    }
    const container = document.getElementById("view-content");
    const currentUsername = this.currentUser?.username || "admin";
    container.innerHTML = `
      <div class="card" style="max-width:640px;">
        <div class="card-header">
          <span class="card-title">Change Admin Username &amp; Password</span>
        </div>
        <form id="page-admin-credentials-form" novalidate>
          <div style="padding:24px;">
            ${this._buildAdminCredentialsFieldsHtml(currentUsername, "page-admin")}
          </div>
          <div class="modal-footer">
            <button type="submit" id="page-admin-credentials-submit-btn" class="btn btn-primary">Save Changes</button>
          </div>
        </form>
      </div>
    `;
    this._bindAdminCredentialsForm("page-admin", () => {
      this.renderAdminCredentialsView();
    });
  },

  showAdminCredentialsModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can change admin credentials.", "warning");
      return;
    }

    const currentUsername = this.currentUser?.username || "admin";
    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    container.innerHTML = `
      <div class="modal-header">
        <h3>Change Admin Username &amp; Password</h3>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="admin-credentials-form" novalidate>
        <div class="modal-body">
          ${this._buildAdminCredentialsFieldsHtml(currentUsername, "admin")}
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" id="admin-credentials-submit-btn" class="btn btn-primary">Save Changes</button>
        </div>
      </form>
    `;
    modal.style.display = "flex";

    this._bindAdminCredentialsForm("admin", () => {
      this.closeModal();
      if (this.activeModule === "users-customers" || this.activeModule === "admin-credentials") {
        this.navigate(this.activeModule);
      }
    });
  },

  _buildDatabaseConfigFieldsHtml(current, prefix = "db") {
    const isPg = String(current.dialect || "").toLowerCase().startsWith("postgres");
    const activeSummary = isPg
      ? `PostgreSQL · ${current.host || "localhost"}:${current.port || 5432}/${current.database || "smart_hotel_db"} (user: ${current.username || "postgres"})`
      : `${String(current.dialect || "sqlite").toUpperCase()} · ${current.database || "local file"}`;

    const defaultHost = isPg && current.host ? current.host : "localhost";
    const defaultPort = isPg && current.port ? current.port : 5432;
    const defaultDb = isPg && current.database ? current.database : "smart_hotel_db";
    const defaultUser = isPg && current.username ? current.username : "postgres";

    return `
      <div style="margin-bottom:16px; padding:10px 14px; border-radius:var(--radius-sm); background:#F8FAFC; border:1px solid var(--border-color); font-size:13px; color:var(--text-muted);">
        Active database: <b style="color:var(--primary);">${this.escapeHtml(activeSummary)}</b>
      </div>
      <div style="display:grid; grid-template-columns:2fr 1fr; gap:12px;">
        <div class="form-group">
          <label class="form-label" for="${prefix}-host">PostgreSQL Host</label>
          <input type="text" id="${prefix}-host" class="form-control" value="${this.escapeHtml(defaultHost)}" placeholder="localhost" required />
        </div>
        <div class="form-group">
          <label class="form-label" for="${prefix}-port">Port</label>
          <input type="number" id="${prefix}-port" class="form-control" value="${this.escapeHtml(String(defaultPort))}" min="1" max="65535" required />
        </div>
      </div>
      <div class="form-group">
        <label class="form-label" for="${prefix}-name">Database Name</label>
        <input type="text" id="${prefix}-name" class="form-control" value="${this.escapeHtml(defaultDb)}" placeholder="smart_hotel_db" required />
      </div>
      <div class="form-group">
        <label class="form-label" for="${prefix}-username">PostgreSQL Username</label>
        <input type="text" id="${prefix}-username" class="form-control" value="${this.escapeHtml(defaultUser)}" placeholder="postgres" required autocomplete="username" />
      </div>
      <div class="form-group" style="margin-bottom:0;">
        <label class="form-label" for="${prefix}-password">PostgreSQL Password</label>
        <div class="password-input-wrap">
          <input type="password" id="${prefix}-password" class="form-control" placeholder="Enter PostgreSQL password" required autocomplete="current-password" />
          <button type="button" id="toggle-${prefix}-password" class="password-toggle-btn" aria-label="Show password">Show</button>
        </div>
      </div>
      <div id="${prefix}-config-error" class="auth-error" style="margin-top:12px; margin-bottom:0;"></div>
    `;
  },

  _bindDatabaseConfigForm(prefix = "db", onSuccess = null) {
    this.bindPasswordToggle(`toggle-${prefix}-password`, `${prefix}-password`);

    const form = document.getElementById(`${prefix}-config-form`);
    const errorEl = document.getElementById(`${prefix}-config-error`);
    const submitBtn = document.getElementById(`${prefix}-config-submit-btn`);

    const showErr = (msg) => {
      errorEl.textContent = msg;
      errorEl.style.display = msg ? "block" : "none";
    };

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      showErr("");

      const host = document.getElementById(`${prefix}-host`).value.trim();
      const port = Number(document.getElementById(`${prefix}-port`).value);
      const database = document.getElementById(`${prefix}-name`).value.trim();
      const username = document.getElementById(`${prefix}-username`).value.trim();
      const password = document.getElementById(`${prefix}-password`).value;

      if (!host) {
        showErr("Please enter the PostgreSQL host.");
        return;
      }
      if (!Number.isInteger(port) || port < 1 || port > 65535) {
        showErr("Please enter a valid port between 1 and 65535.");
        return;
      }
      if (!/^[a-zA-Z0-9_-]{1,63}$/.test(database)) {
        showErr("Database name must be 1-63 characters (letters, numbers, '-', or '_').");
        return;
      }
      if (!username) {
        showErr("Please enter the PostgreSQL username.");
        return;
      }
      if (!password) {
        showErr("Please enter the PostgreSQL password.");
        return;
      }

      submitBtn.disabled = true;
      submitBtn.textContent = "Testing & Saving...";
      try {
        const res = await ApiClient.updateDatabaseConfig({
          host,
          port,
          database,
          username,
          password
        });
        this.showToast(res.message || "PostgreSQL database configured successfully.", "success");
        if (onSuccess) onSuccess(res);
      } catch (err) {
        showErr(err.message || "Failed to connect to PostgreSQL.");
      } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = "Test & Save Database";
      }
    });
  },

  async renderDatabaseConfigView() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can configure the database.", "warning");
      return;
    }

    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading database configuration...</div>`;

    let current = { dialect: "postgresql", host: "localhost", port: 5432, database: "smart_hotel_db", username: "postgres", has_password: false };
    try {
      current = await ApiClient.getDatabaseConfig();
    } catch (err) {
      this.showToast(`Could not load current database info: ${err.message}`, "warning");
    }

    container.innerHTML = `
      <div class="card" style="max-width:640px;">
        <div class="card-header">
          <span class="card-title">Configure PostgreSQL Database</span>
        </div>
        <form id="page-db-config-form" novalidate>
          <div style="padding:24px;">
            ${this._buildDatabaseConfigFieldsHtml(current, "page-db")}
          </div>
          <div class="modal-footer">
            <button type="submit" id="page-db-config-submit-btn" class="btn btn-primary">Test &amp; Save Database</button>
          </div>
        </form>
      </div>
    `;

    this._bindDatabaseConfigForm("page-db", () => {
      this.renderDatabaseConfigView();
    });
  },

  async showDatabaseConfigModal() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can configure the database.", "warning");
      return;
    }

    const modal = document.getElementById("main-modal");
    const container = document.getElementById("modal-container");
    modal.style.display = "flex";
    container.innerHTML = `
      <div class="modal-header">
        <h3>Configure PostgreSQL Database</h3>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <div class="modal-body" style="text-align:center; color:var(--text-muted);">
        Loading current database configuration...
      </div>
    `;

    let current = { dialect: "postgresql", host: "localhost", port: 5432, database: "smart_hotel_db", username: "postgres", has_password: false };
    try {
      current = await ApiClient.getDatabaseConfig();
    } catch (err) {
      this.showToast(`Could not load current database info: ${err.message}`, "warning");
    }

    container.innerHTML = `
      <div class="modal-header">
        <h3>Configure PostgreSQL Database</h3>
        <button type="button" style="border:none; background:none; font-size:20px; cursor:pointer;" onclick="App.closeModal()">✕</button>
      </div>
      <form id="db-config-form" novalidate>
        <div class="modal-body">
          ${this._buildDatabaseConfigFieldsHtml(current, "db")}
        </div>
        <div class="modal-footer">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" id="db-config-submit-btn" class="btn btn-primary">Test &amp; Save Database</button>
        </div>
      </form>
    `;

    this._bindDatabaseConfigForm("db", () => {
      this.closeModal();
      this.navigate(this.activeModule);
    });
  },

  _formatBytes(bytes) {
    const num = Number(bytes || 0);
    if (num < 1024) return `${num} B`;
    if (num < 1024 * 1024) return `${(num / 1024).toFixed(1)} KB`;
    return `${(num / (1024 * 1024)).toFixed(2)} MB`;
  },

  showChefBroadcastModal() {
    this.openModal(`
      <div class="modal-header">
        <h3>Message All Chefs</h3>
        <button class="modal-close" onclick="App.closeModal()">&times;</button>
      </div>
      <form id="chef-broadcast-form" style="padding:20px;">
        <div class="form-group">
          <label class="form-label" for="chef-msg-priority">Priority</label>
          <select id="chef-msg-priority" class="form-control">
            <option value="normal">Normal</option>
            <option value="urgent">Urgent</option>
          </select>
        </div>
        <div class="form-group">
          <label class="form-label" for="chef-msg-text">Message</label>
          <textarea id="chef-msg-text" class="form-control" rows="3" placeholder="e.g. Table 5 guest requested less spicy / Rush order for Room 204" required></textarea>
        </div>
        <div style="display:flex; justify-content:flex-end; gap:10px; margin-top:16px;">
          <button type="button" class="btn btn-outline" onclick="App.closeModal()">Cancel</button>
          <button type="submit" id="chef-msg-submit-btn" class="btn btn-primary">Send to All Chefs</button>
        </div>
      </form>
    `);

    const form = document.getElementById("chef-broadcast-form");
    form?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const btn = document.getElementById("chef-msg-submit-btn");
      const message = document.getElementById("chef-msg-text").value.trim();
      const priority = document.getElementById("chef-msg-priority").value;
      if (!message) return;
      btn.disabled = true;
      btn.textContent = "Sending...";
      try {
        const res = await ApiClient.sendChefMessage({ message, priority });
        this.showToast(
          `Message sent to all chefs (${res.delivered_connections} online, ${res.total_chefs} active).`,
          "success"
        );
        this.closeModal();
      } catch (err) {
        this.showToast(err.message || "Failed to send message to chefs.", "danger");
        btn.disabled = false;
        btn.textContent = "Send to All Chefs";
      }
    });
  },

  _formatBackupTime(isoStr) {
    if (!isoStr) return "Not yet run";
    const parsed = new Date(isoStr);
    if (Number.isNaN(parsed.getTime())) return String(isoStr).replace("T", " ");
    return parsed.toLocaleString("en-IN", {
      day: "2-digit",
      month: "short",
      year: "numeric",
      hour: "2-digit",
      minute: "2-digit",
      hour12: true
    });
  },

  async renderDataBackupsView() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can manage data backups.", "warning");
      return;
    }

    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading backup status...</div>`;

    let statusData = null;
    try {
      statusData = await ApiClient.getBackupStatus();
    } catch (err) {
      container.innerHTML = `<div class="card" style="padding:24px; color:var(--danger);">Failed to load backup status: ${this.escapeHtml(err.message)}</div>`;
      return;
    }

    const lastStatusBadge = statusData.last_backup_status === "success"
      ? `<span class="badge badge-success">Success</span>`
      : statusData.last_backup_status === "failed"
        ? `<span class="badge badge-danger">Failed</span>`
        : `<span class="badge badge-warning">Never Run</span>`;

    const backups = Array.isArray(statusData.backups) ? statusData.backups : [];
    const rowsHtml = backups.length === 0
      ? `<tr><td colspan="4" style="text-align:center; color:var(--text-muted); padding:28px;">No backups found yet. Click <b>Backup Now</b> to create your first backup.</td></tr>`
      : backups.map((b) => `
          <tr>
            <td><code style="font-size:13px; color:var(--primary);">${this.escapeHtml(b.filename)}</code></td>
            <td>${this.escapeHtml(this._formatBackupTime(b.created_at))}</td>
            <td><span class="badge badge-neutral">${this.escapeHtml(this._formatBytes(b.size_bytes))}</span></td>
            <td style="text-align:right; white-space:nowrap;">
              <button type="button" class="btn btn-outline btn-sm backup-download-btn" data-filename="${this.escapeHtml(b.filename)}" style="margin-right:6px;">Download</button>
              <button type="button" class="btn btn-danger-outline btn-sm backup-delete-btn" data-filename="${this.escapeHtml(b.filename)}">Delete</button>
            </td>
          </tr>
        `).join("");

    container.innerHTML = `
      <div style="display:grid; grid-template-columns:repeat(auto-fit, minmax(360px, 1fr)); gap:20px; align-items:stretch;">
        <div class="card" style="display:flex; flex-direction:column;">
          <div class="card-header" style="display:flex; justify-content:space-between; align-items:center;">
            <span class="card-title">Backup Status &amp; Manual Run</span>
            <button type="button" id="backup-run-now-btn" class="btn btn-primary btn-sm">Backup Now</button>
          </div>
          <div style="padding:20px; display:flex; flex-direction:column; justify-content:space-between; gap:16px; flex:1; font-size:14px;">
            <div style="display:grid; gap:12px;">
              <div style="display:flex; justify-content:space-between; align-items:center; padding-bottom:10px; border-bottom:1px solid var(--border-color);">
                <span style="color:var(--text-muted);">Active Database</span>
                <span class="badge badge-info">${this.escapeHtml(String(statusData.dialect || "").toUpperCase())}</span>
              </div>
              <div style="display:flex; justify-content:space-between; align-items:center; padding-bottom:10px; border-bottom:1px solid var(--border-color);">
                <span style="color:var(--text-muted);">Last Backup</span>
                <span style="display:flex; align-items:center; gap:8px;">
                  <b>${this.escapeHtml(this._formatBackupTime(statusData.last_backup_at))}</b>
                  ${lastStatusBadge}
                </span>
              </div>
              <div style="display:flex; justify-content:space-between; align-items:center; gap:12px;">
                <span style="color:var(--text-muted);">Latest File</span>
                <code style="font-size:12px; word-break:break-all; text-align:right;">${this.escapeHtml(statusData.last_backup_file || "—")}</code>
              </div>
              ${statusData.last_backup_error ? `<div style="color:#B91C1C; background:#FEF2F2; border:1px solid #FECACA; padding:10px 12px; border-radius:var(--radius-sm); font-size:13px;">Last Error: ${this.escapeHtml(statusData.last_backup_error)}</div>` : ""}
            </div>
            <div style="background:#F8FAFC; border:1px solid var(--border-color); border-radius:var(--radius-sm); padding:12px 14px; color:var(--text-muted); font-size:12.5px; line-height:1.5;">
              Backups are stored locally on the server. For extra safety against hardware failure, point the <b>Backup Folder</b> to a OneDrive-synced folder or external drive.
            </div>
          </div>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Automatic Backup Schedule</span>
          </div>
          <form id="backup-schedule-form" style="padding:20px;">
            <div class="form-group" style="display:flex; align-items:center; gap:10px; margin-bottom:16px;">
              <input type="checkbox" id="backup-enabled" ${statusData.enabled ? "checked" : ""} style="width:16px; height:16px;" />
              <label class="form-label" for="backup-enabled" style="margin:0; cursor:pointer;">Enable Automatic Scheduled Backups</label>
            </div>
            <div style="display:grid; grid-template-columns:1fr 1fr; gap:12px;">
              <div class="form-group">
                <label class="form-label" for="backup-frequency">Frequency</label>
                <select id="backup-frequency" class="form-control">
                  <option value="daily" ${statusData.frequency === "daily" ? "selected" : ""}>Daily</option>
                  <option value="hourly" ${statusData.frequency === "hourly" ? "selected" : ""}>Hourly</option>
                  <option value="weekly" ${statusData.frequency === "weekly" ? "selected" : ""}>Weekly</option>
                </select>
              </div>
              <div class="form-group">
                <label class="form-label" for="backup-time">Time of Day (24h)</label>
                <input type="time" id="backup-time" class="form-control" value="${this.escapeHtml(statusData.time_of_day || "02:00")}" required />
              </div>
            </div>
            <div style="display:grid; grid-template-columns:1fr 2fr; gap:12px;">
              <div class="form-group">
                <label class="form-label" for="backup-retention">Retention (Days)</label>
                <input type="number" id="backup-retention" class="form-control" min="1" max="365" value="${Number(statusData.retention_days || 30)}" required />
              </div>
              <div class="form-group">
                <label class="form-label" for="backup-dir">Backup Folder</label>
                <input type="text" id="backup-dir" class="form-control" value="${this.escapeHtml(statusData.backup_dir || "")}" required />
              </div>
            </div>
            <button type="submit" id="backup-save-schedule-btn" class="btn btn-primary">Save Schedule</button>
          </form>
        </div>
      </div>

      <div class="card" style="margin-top:20px;">
        <div class="card-header" style="display:flex; justify-content:space-between; align-items:center;">
          <span class="card-title">Saved Backup Files (${backups.length})</span>
        </div>
        <div class="table-responsive">
          <table class="data-table">
            <thead>
              <tr>
                <th>Filename</th>
                <th>Created At</th>
                <th>Size</th>
                <th style="text-align:right;">Actions</th>
              </tr>
            </thead>
            <tbody>${rowsHtml}</tbody>
          </table>
        </div>
      </div>
    `;

    const runBtn = document.getElementById("backup-run-now-btn");
    runBtn?.addEventListener("click", async () => {
      runBtn.disabled = true;
      runBtn.textContent = "Backing up...";
      try {
        const res = await ApiClient.runBackupNow();
        this.showToast(res.message || "Backup completed.", "success");
        this.renderDataBackupsView();
      } catch (err) {
        this.showToast(err.message || "Backup failed.", "danger");
        runBtn.disabled = false;
        runBtn.textContent = "Backup Now";
      }
    });

    const form = document.getElementById("backup-schedule-form");
    form?.addEventListener("submit", async (e) => {
      e.preventDefault();
      const saveBtn = document.getElementById("backup-save-schedule-btn");
      saveBtn.disabled = true;
      saveBtn.textContent = "Saving...";
      try {
        await ApiClient.updateBackupConfig({
          enabled: document.getElementById("backup-enabled").checked,
          frequency: document.getElementById("backup-frequency").value,
          time_of_day: document.getElementById("backup-time").value || "02:00",
          retention_days: parseInt(document.getElementById("backup-retention").value, 10) || 30,
          backup_dir: document.getElementById("backup-dir").value.trim()
        });
        this.showToast("Backup schedule saved.", "success");
        this.renderDataBackupsView();
      } catch (err) {
        this.showToast(err.message || "Could not save schedule.", "danger");
        saveBtn.disabled = false;
        saveBtn.textContent = "Save Schedule";
      }
    });

    container.querySelectorAll(".backup-download-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const filename = btn.getAttribute("data-filename");
        btn.disabled = true;
        try {
          await ApiClient.downloadBackupFile(filename);
          this.showToast(`Download ready: ${filename}`, "info");
        } catch (err) {
          this.showToast(err.message || "Download failed.", "danger");
        } finally {
          btn.disabled = false;
        }
      });
    });

    container.querySelectorAll(".backup-delete-btn").forEach((btn) => {
      btn.addEventListener("click", async () => {
        const filename = btn.getAttribute("data-filename");
        try {
          await ApiClient.deleteBackupFile(filename);
          this.showToast(`Deleted ${filename}`, "info");
          this.renderDataBackupsView();
        } catch (err) {
          this.showToast(err.message || "Delete failed.", "danger");
        }
      });
    });
  },

  async renderUpiSettingsView() {
    if (!this.isAdmin()) {
      this.showToast("Only admins can manage UPI payment settings.", "warning");
      return;
    }

    const container = document.getElementById("view-content");
    container.innerHTML = `<div style="text-align:center; padding:40px;">Loading UPI payment settings...</div>`;

    let current = { upi_id: "", payee_name: "" };
    try {
      current = await ApiClient.getUpiSettings();
    } catch (err) {
      this.showToast(`Could not load UPI settings: ${err.message}`, "warning");
    }

    container.innerHTML = `
      <div style="display:grid; grid-template-columns:minmax(320px, 600px) minmax(240px, 320px); gap:20px; align-items:start;">
        <div class="card">
          <div class="card-header">
            <span class="card-title">Merchant UPI Payment Settings</span>
          </div>
          <form id="upi-settings-form" novalidate>
            <div style="padding:24px;">
              <div style="margin-bottom:16px; padding:10px 14px; border-radius:var(--radius-sm); background:#F8FAFC; border:1px solid var(--border-color); font-size:13px; color:var(--text-muted);">
                Active UPI ID: <b style="color:var(--primary);">${this.escapeHtml(current.upi_id || "Not configured")}</b>
              </div>
              <div class="form-group">
                <label class="form-label" for="admin-upi-id">Merchant / Admin UPI ID</label>
                <input type="text" id="admin-upi-id" class="form-control" value="${this.escapeHtml(current.upi_id || "")}" placeholder="e.g. yourname@okicici or hotel@upi" required />
              </div>
              <div class="form-group" style="margin-bottom:0;">
                <label class="form-label" for="admin-upi-payee">Payee / Business Name <span style="font-weight:400; color:var(--text-muted);">(shown in customer's UPI app)</span></label>
                <input type="text" id="admin-upi-payee" class="form-control" value="${this.escapeHtml(current.payee_name || "")}" placeholder="e.g. HOTEL THE WHITE PALACE" maxlength="100" />
              </div>
              <div id="upi-settings-error" class="auth-error" style="margin-top:12px; margin-bottom:0;"></div>
            </div>
            <div class="modal-footer">
              <button type="button" id="upi-preview-btn" class="btn btn-outline">Preview QR</button>
              <button type="submit" id="upi-settings-submit-btn" class="btn btn-primary">Save UPI ID</button>
            </div>
          </form>
        </div>

        <div class="card">
          <div class="card-header">
            <span class="card-title">Customer QR Preview</span>
          </div>
          <div id="admin-upi-qr-preview" style="padding:24px; text-align:center; color:var(--text-muted); font-size:13px;">
            Loading QR preview...
          </div>
        </div>
      </div>
    `;

    const form = document.getElementById("upi-settings-form");
    const upiInput = document.getElementById("admin-upi-id");
    const payeeInput = document.getElementById("admin-upi-payee");
    const errorEl = document.getElementById("upi-settings-error");
    const previewBtn = document.getElementById("upi-preview-btn");
    const submitBtn = document.getElementById("upi-settings-submit-btn");
    const previewHost = document.getElementById("admin-upi-qr-preview");

    const showErr = (msg) => {
      errorEl.textContent = msg;
      errorEl.style.display = msg ? "block" : "none";
    };

    const loadPreview = async () => {
      const upiId = upiInput.value.trim();
      const payeeName = payeeInput.value.trim();
      if (!upiId || !/^[a-zA-Z0-9._-]{2,}@[a-zA-Z0-9.-]{2,}$/.test(upiId)) {
        previewHost.innerHTML = `<div style="color:var(--text-muted);">Enter a valid UPI ID (e.g. <b>merchant@okicici</b>) to preview the customer QR code.</div>`;
        return;
      }
      previewHost.innerHTML = `Generating sample ₹100.00 QR...`;
      try {
        const data = await ApiClient.getUpiQr({
          amount: 100,
          upi_id: upiId,
          ...(payeeName ? { payee_name: payeeName } : {}),
          note: "Sample Test Payment"
        });
        previewHost.innerHTML = `
          <div style="display:inline-block; background:#FFFFFF; padding:10px; border-radius:10px; border:1px solid var(--border-color); margin-bottom:10px;">
            ${data.svg}
          </div>
          <div style="font-size:12px; color:var(--text-muted);">
            Payee: <b style="color:var(--primary);">${this.escapeHtml(data.payee_name)}</b><br/>
            UPI ID: <b style="color:var(--primary);">${this.escapeHtml(data.upi_id)}</b>
          </div>
        `;
      } catch (err) {
        previewHost.innerHTML = `<div style="color:var(--danger);">${this.escapeHtml(err.message)}</div>`;
      }
    };

    previewBtn.addEventListener("click", loadPreview);
    loadPreview();

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      showErr("");

      const upiId = upiInput.value.trim();
      const payeeName = payeeInput.value.trim();

      if (!/^[a-zA-Z0-9._-]{2,}@[a-zA-Z0-9.-]{2,}$/.test(upiId)) {
        showErr("Please enter a valid UPI ID (e.g. merchant@okicici).");
        return;
      }

      submitBtn.disabled = true;
      submitBtn.textContent = "Saving...";
      try {
        const res = await ApiClient.updateUpiSettings({
          upi_id: upiId,
          payee_name: payeeName || null
        });
        localStorage.removeItem("shs_upi_id");
        this.showToast(res.message || "UPI ID saved successfully.", "success");
        this.renderUpiSettingsView();
      } catch (err) {
        showErr(err.message || "Failed to update UPI settings.");
      } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = "Save UPI ID";
      }
    });
  },

  async checkLicenseBanner() {
    try {
      const status = await ApiClient.getLicenseStatus();
      if (status.is_expired) {
        this.renderLicenseExpiredLockScreen(status);
        return;
      }
      const host = document.getElementById("license-alert-banner");
      if (!host) return;
      if (status.status === "expiring_soon") {
        host.innerHTML = `
          <div style="margin:12px 24px 0; padding:10px 16px; border-radius:8px; background:#FFFBEB; border:1px solid #FCD34D; color:#92400E; display:flex; align-items:center; justify-content:space-between; gap:12px; font-size:13px; font-weight:600;">
            <span>Software license expiring on ${this.escapeHtml(status.expiry_display)} (${status.days_remaining} day(s) left). Please contact your software provider to renew.</span>
          </div>
        `;
      } else {
        host.innerHTML = "";
      }
    } catch {
      // Ignore transient network errors
    }
  },

  renderLicenseExpiredLockScreen(status) {
    const root = document.getElementById("root");
    root.innerHTML = `
      <div class="auth-screen">
        <div class="auth-card" style="text-align:center;">
          ${this.renderAuthHeader("Software License Expired", "This terminal is locked until the software license is renewed.")}
          <div style="margin:16px 0; padding:14px; border-radius:var(--radius-sm); background:#FEF2F2; border:1px solid #FCA5A5; color:#991B1B; font-size:14px; font-weight:600;">
            Last Date Expired: ${this.escapeHtml(status?.expiry_display || "31/03/2027")}
          </div>
          <p style="font-size:13px; color:var(--text-muted); margin-bottom:20px;">
            Please contact your software provider to renew the license policy and reactivate the system.
          </p>
          <button type="button" id="lock-logout-btn" class="btn btn-primary auth-submit-btn">Return to Login</button>
        </div>
      </div>
    `;
    document.getElementById("lock-logout-btn").addEventListener("click", () => ApiClient.logout());
  },

  renderVendorOtpStep(email, loginRes) {
    const root = document.getElementById("root");
    const infoText = loginRes.message || `A 6-digit OTP has been sent to ${email}.`;

    root.innerHTML = `
      <div class="auth-screen">
        <div class="auth-card">
          ${this.renderAuthHeader("Verify Login OTP", "Enter the 6-digit verification code sent to your email.")}
          <div class="auth-info" style="display:block; margin-bottom:14px;">${this.escapeHtml(infoText)}</div>
          <form id="vendor-otp-form" novalidate>
            <div class="form-group">
              <label class="form-label" for="vendor-otp-code">6-Digit OTP</label>
              <input type="text" id="vendor-otp-code" class="form-control" placeholder="Enter 6-digit OTP" maxlength="6" inputmode="numeric" required autocomplete="one-time-code" />
            </div>
            <div id="vendor-otp-error" class="auth-error"></div>
            <button type="submit" id="vendor-otp-submit-btn" class="btn btn-primary auth-submit-btn">Verify &amp; Open Panel</button>
          </form>
          <div class="auth-footer-switch" style="margin-top:14px;">
            <button type="button" class="auth-link-btn" id="vendor-otp-back-btn">Back to Login</button>
          </div>
        </div>
      </div>
    `;

    const form = document.getElementById("vendor-otp-form");
    const otpInput = document.getElementById("vendor-otp-code");
    const errEl = document.getElementById("vendor-otp-error");
    const submitBtn = document.getElementById("vendor-otp-submit-btn");
    otpInput.focus();

    document.getElementById("vendor-otp-back-btn").addEventListener("click", () => this.renderLogin(email));

    form.addEventListener("submit", async (e) => {
      e.preventDefault();
      errEl.style.display = "none";
      const code = otpInput.value.trim();
      if (!/^\d{6}$/.test(code)) {
        errEl.textContent = "Please enter a valid 6-digit OTP.";
        errEl.style.display = "block";
        return;
      }

      submitBtn.disabled = true;
      submitBtn.textContent = "Verifying...";
      try {
        const res = await ApiClient.verifyVendorOtp(email, code);
        this.renderVendorRenewPanel(res.vendor_token, res.license_status);
      } catch (err) {
        errEl.textContent = err.message || "Invalid or expired OTP.";
        errEl.style.display = "block";
      } finally {
        submitBtn.disabled = false;
        submitBtn.textContent = "Verify & Open Panel";
      }
    });
  },

  renderVendorRenewPanel(vendorToken, initialStatus) {
    const root = document.getElementById("root");
    root.innerHTML = `
      <div class="auth-screen">
        <div class="auth-card" style="max-width:520px;">
          ${this.renderAuthHeader("License Renewal Panel", "Manage software validity and renewal policy.")}

          <form id="vendor-renew-form" novalidate>
            <div id="vendor-license-summary" style="display:grid; grid-template-columns:1fr 1fr; gap:12px; margin-bottom:16px;"></div>

            <div class="form-group">
              <label class="form-label" for="vendor-renew-duration">Renewal Policy</label>
              <select id="vendor-renew-duration" class="form-control">
                <option value="12" selected>Extend by 1 Year (12 Months)</option>
                <option value="6">Extend by 6 Months</option>
                <option value="24">Extend by 2 Years (24 Months)</option>
                <option value="custom">Set Custom Last Date</option>
              </select>
            </div>

            <div class="form-group" id="vendor-custom-date-group" style="display:none;">
              <label class="form-label" for="vendor-custom-date">New Last Date</label>
              <input type="date" id="vendor-custom-date" class="form-control" />
            </div>

            <div id="vendor-renew-error" class="auth-error"></div>
            <div id="vendor-renew-success" class="auth-success"></div>
            <button type="submit" id="vendor-renew-submit-btn" class="btn btn-primary auth-submit-btn">Update &amp; Renew License</button>
          </form>

          <div class="auth-footer-switch" style="margin-top:16px;">
            <button type="button" class="auth-link-btn" id="vendor-back-btn">Back to Login</button>
          </div>
        </div>
      </div>
    `;

    const renewForm = document.getElementById("vendor-renew-form");
    const summaryEl = document.getElementById("vendor-license-summary");
    const durationSelect = document.getElementById("vendor-renew-duration");
    const customGroup = document.getElementById("vendor-custom-date-group");
    const customDateInput = document.getElementById("vendor-custom-date");
    const renewErr = document.getElementById("vendor-renew-error");
    const renewSuccess = document.getElementById("vendor-renew-success");
    const renewBtn = document.getElementById("vendor-renew-submit-btn");

    const renderSummary = (license) => {
      const badgeColor = license.is_expired ? "var(--danger)" : (license.status === "expiring_soon" ? "#D97706" : "var(--success)");
      const statusLabel = license.is_expired ? "EXPIRED" : (license.status === "expiring_soon" ? "EXPIRING SOON" : "ACTIVE");
      summaryEl.innerHTML = `
        <div style="padding:12px 14px; border-radius:var(--radius-sm); background:#F8FAFC; border:1px solid var(--border-color);">
          <div style="font-size:12px; color:var(--text-muted); margin-bottom:4px;">Current Last Date</div>
          <div style="font-size:17px; font-weight:700; color:var(--primary);">${this.escapeHtml(license.expiry_display)}</div>
        </div>
        <div style="padding:12px 14px; border-radius:var(--radius-sm); background:#F8FAFC; border:1px solid var(--border-color);">
          <div style="font-size:12px; color:var(--text-muted); margin-bottom:4px;">Policy Status</div>
          <div style="font-size:15px; font-weight:700; color:${badgeColor};">${statusLabel} (${license.days_remaining}d)</div>
        </div>
      `;
      customDateInput.value = license.expiry_date || "2027-03-31";
    };

    renderSummary(initialStatus || { expiry_date: "2027-03-31", expiry_display: "31/03/2027", status: "active", is_expired: false, days_remaining: 0 });

    durationSelect.addEventListener("change", () => {
      customGroup.style.display = durationSelect.value === "custom" ? "block" : "none";
    });

    document.getElementById("vendor-back-btn").addEventListener("click", () => {
      window.location.hash = "";
      this.renderLogin();
    });

    renewForm.addEventListener("submit", async (e) => {
      e.preventDefault();
      renewErr.style.display = "none";
      renewSuccess.style.display = "none";

      const mode = durationSelect.value;
      const payload = {};
      if (mode === "custom") {
        const picked = customDateInput.value.trim();
        if (!picked) {
          renewErr.textContent = "Please select a new last date.";
          renewErr.style.display = "block";
          return;
        }
        payload.new_expiry_date = picked;
      } else {
        payload.extend_months = Number(mode);
      }

      renewBtn.disabled = true;
      renewBtn.textContent = "Updating...";
      try {
        const updated = await ApiClient.renewVendorLicense(payload, vendorToken);
        renderSummary(updated);
        renewSuccess.textContent = updated.message || "License renewed successfully.";
        renewSuccess.style.display = "block";
      } catch (err) {
        renewErr.textContent = err.message || "Failed to renew license.";
        renewErr.style.display = "block";
      } finally {
        renewBtn.disabled = false;
        renewBtn.textContent = "Update & Renew License";
      }
    });
  },

  showToast(message, type = "info") {
    const container = document.getElementById("toast-container");
    if (!container) return;
    const toast = document.createElement("div");
    toast.style.cssText = `
      background: ${type === 'success' ? '#16A34A' : (type === 'danger' ? '#DC2626' : (type === 'warning' ? '#D97706' : '#172B4D'))};
      color: #FFF; padding: 12px 18px; border-radius: 8px; font-size: 13px; font-weight: 500;
      box-shadow: 0 4px 12px rgba(0,0,0,0.15); display: flex; align-items: center; gap: 8px;
    `;
    toast.innerText = message;
    container.appendChild(toast);
    setTimeout(() => toast.remove(), 4000);
  }
};

window.addEventListener("DOMContentLoaded", () => {
  try {
    App.init();
  } catch (err) {
    console.error("App init failed:", err);
    App.renderLogin();
  }
});
