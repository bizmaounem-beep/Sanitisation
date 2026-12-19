// Single Page Application state and view controller

const App = {
    state: {
        currentUser: null,
        currentView: 'dashboard',
        facilityNodes: [],
        protocols: [],
        inventoryItems: [],
        tasks: [],
        activeTimerInterval: null,
        activeTimerTaskId: null,
        clockInterval: null,
        globalListenersSetup: false
    },

    escapeHTML(str) {
        if (str === null || str === undefined) return '';
        return String(str)
            .replace(/&/g, '&amp;')
            .replace(/</g, '&lt;')
            .replace(/>/g, '&gt;')
            .replace(/"/g, '&quot;')
            .replace(/'/g, '&#039;');
    },

    // --- Toast Notifications ---
    showToast(message, type = 'success') {
        const container = document.getElementById('toast-container');
        if (!container) return;

        const toast = document.createElement('div');
        toast.className = `toast toast-${type}`;
        const span = document.createElement('span');
        span.textContent = message;
        toast.appendChild(span);
        container.appendChild(toast);

        setTimeout(() => {
            toast.style.opacity = '0';
            setTimeout(() => toast.remove(), 300);
        }, 3000);
    },

    renderAvatar(user, sizeClass = '') {
        if (!user) return '';
        const sizeLg = sizeClass.includes('avatar-lg');
        const sizeSm = sizeClass.includes('avatar-sm');

        if (user.profile_image) {
            return `<img src="/static/uploads/${this.escapeHTML(user.profile_image)}" class="avatar ${sizeClass}" alt="${this.escapeHTML(user.name)}">`;
        }

        const nameParts = (user.name || 'U').trim().split(/\s+/);
        let initials = '';
        if (nameParts.length > 1) {
            initials = nameParts[0][0] + nameParts[nameParts.length - 1][0];
        } else if (nameParts.length === 1 && nameParts[0].length > 0) {
            initials = nameParts[0].substring(0, Math.min(2, nameParts[0].length));
        } else {
            initials = 'U';
        }
        initials = initials.toUpperCase();

        let placeholderSizeClass = 'avatar-placeholder-md';
        if (sizeLg) placeholderSizeClass = 'avatar-placeholder-lg';
        if (sizeSm) placeholderSizeClass = 'avatar-placeholder-sm';

        return `<div class="avatar-placeholder ${placeholderSizeClass}">${this.escapeHTML(initials)}</div>`;
    },

    handleUserPhotoUpload(input, containerId, dataFieldId) {
        const file = input.files[0];
        if (!file) return;

        const reader = new FileReader();
        reader.onload = (e) => {
            const container = document.getElementById(containerId);
            if (container) {
                container.innerHTML = `<img src="${e.target.result}" class="avatar-lg" style="border-radius:50%; object-fit:cover;">`;
            }
            const field = document.getElementById(dataFieldId);
            if (field) field.value = e.target.result; // base64 string
        };
        reader.readAsDataURL(file);
    },

    openMyProfileModal() {
        const user = this.state.currentUser;
        if (!user) return;

        document.getElementById('profile-name').value = user.name;
        document.getElementById('profile-username').value = user.username;
        document.getElementById('profile-phone').value = user.phone || '';
        const emailEl = document.getElementById('profile-email');
        if (emailEl) emailEl.value = user.email || '';
        document.getElementById('profile-password').value = '';
        document.getElementById('profile-confirm-password').value = '';
        document.getElementById('profile-photo-data').value = '';
        const profileFile = document.getElementById('profile-file');
        if (profileFile) profileFile.value = '';

        document.getElementById('profile-avatar-container').innerHTML = this.renderAvatar(user, 'avatar-lg');

        const smtpSection = document.getElementById('coordinator-smtp-section');
        if (smtpSection) {
            if (user.role === 'coordinator') {
                smtpSection.style.display = 'block';
                this.loadEmailSettingsIntoUI();
            } else {
                smtpSection.style.display = 'none';
            }
        }

        document.getElementById('profile-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    async loadEmailSettingsIntoUI() {
        try {
            const s = await API.getEmailSettings();
            if (!s) return;
            const en = document.getElementById('smtp-enabled');
            const em = document.getElementById('smtp-email');
            const pw = document.getElementById('smtp-password');
            if (en) en.checked = Boolean(s.smtp_enabled);
            if (em) em.value = s.smtp_email || this.state.currentUser?.email || '';
            if (pw) {
                pw.value = '';
                pw.placeholder = s.has_smtp_password ? '•••••••• (saved)' : 'xxxx xxxx xxxx xxxx';
            }
        } catch (err) {
            console.error('Failed to load Gmail recovery settings:', err);
        }
    },

    async handleSaveEmailSettings(e) {
        e.preventDefault();
        const payload = {
            smtp_enabled: Boolean(document.getElementById('smtp-enabled')?.checked),
            smtp_email: (document.getElementById('smtp-email')?.value || '').trim(),
        };
        const pwd = (document.getElementById('smtp-password')?.value || '').trim();
        if (pwd) payload.smtp_password = pwd;

        try {
            await API.updateEmailSettings(payload);
            this.showToast(i18n.t('toast_gmail_saved'), 'success');
            await this.loadEmailSettingsIntoUI();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleSendTestEmail() {
        const email = (document.getElementById('profile-email')?.value || document.getElementById('smtp-email')?.value || '').trim();
        if (!email) {
            this.showToast(i18n.t('toast_enter_gmail_first'), 'warning');
            return;
        }
        try {
            const res = await API.sendTestEmail(email);
            this.showToast(res.message || i18n.t('toast_test_email_sent'), 'success');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleUpdateProfile(e) {
        e.preventDefault();
        const name = document.getElementById('profile-name').value;
        const username = document.getElementById('profile-username').value.trim();
        const phone = document.getElementById('profile-phone').value.trim();
        const email = document.getElementById('profile-email')?.value.trim() || '';
        const password = document.getElementById('profile-password').value;
        const confirmPassword = document.getElementById('profile-confirm-password').value;
        const profile_image = document.getElementById('profile-photo-data').value;

        if (!username) {
            this.showToast(i18n.t('username_empty_error'), "error");
            return;
        }

        if (password && password !== confirmPassword) {
            this.showToast(i18n.t('password_confirm_error'), 'error');
            return;
        }

        const payload = { name, username, phone, email };
        if (password) payload.password = password;
        if (profile_image) payload.profile_image = profile_image;

        try {
            const data = await API.updateProfile(payload);
            this.state.currentUser = data.user;
            this.showToast(i18n.t('update_profile_success'), 'success');
            document.getElementById('profile-modal').style.display = 'none';
            // Refresh just the sidebar user section without resetting current view
            this.refreshSidebarUserInfo();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    toggleSidebar() {
        const sidebar = document.getElementById('app-sidebar');
        const overlay = document.getElementById('sidebar-overlay');
        if (sidebar && overlay) {
            const isOpen = sidebar.classList.toggle('open');
            overlay.style.display = isOpen ? 'block' : 'none';
        }
    },

    closeSidebar() {
        const sidebar = document.getElementById('app-sidebar');
        const overlay = document.getElementById('sidebar-overlay');
        if (sidebar && overlay) {
            sidebar.classList.remove('open');
            overlay.style.display = 'none';
        }
    },

    // --- Theme (Dark Control-Room / Light Washdown-Floor) ---
    initTheme() {
        const saved = localStorage.getItem('sms_theme') || 'dark';
        document.documentElement.setAttribute('data-theme', saved);
        this.updateThemeToggleIcon();
    },

    toggleTheme() {
        const current = document.documentElement.getAttribute('data-theme') || 'dark';
        const next = current === 'light' ? 'dark' : 'light';
        document.documentElement.setAttribute('data-theme', next);
        localStorage.setItem('sms_theme', next);
        this.updateThemeToggleIcon();
    },

    updateThemeToggleIcon() {
        const btn = document.getElementById('theme-toggle-btn');
        if (!btn) return;
        const isLight = document.documentElement.getAttribute('data-theme') === 'light';
        btn.innerHTML = isLight ? Icons.moon(16) : Icons.sun(16);
        btn.setAttribute('title', isLight ? 'Switch to dark mode' : 'Switch to light mode');
    },

    // --- Init Application ---
    init() {
        this.initTheme();
        // Hydrate authentication state
        const storedUser = API.getCurrentUser();
        const storedToken = API.getToken();

        if (storedUser && storedToken) {
            this.state.currentUser = storedUser;
            i18n.setLanguage(storedUser.language || 'en');
            // Restore last visited view (so page reload doesn't always reset to dashboard)
            const lastView = localStorage.getItem('sms_last_view');
            const defaultView = storedUser.role === 'worker' ? 'tasks' : 'dashboard';
            this.showAppLayout(false); // false = don't force reset to dashboard
            // Always switch to some view: last visited or role default
            this.switchView(lastView || defaultView);
        } else {
            this.showLoginPortal();
        }

        this.setupGlobalEventListeners();
        this.setupInactivityTracker();
    },

    refreshSidebarUserInfo() {
        const u = this.state.currentUser;
        if (!u) return;
        const userSection = document.getElementById('sidebar-user-section');
        if (userSection) {
            userSection.innerHTML = `
                ${this.renderAvatar(u, 'avatar-sm')}
                <div style="display:flex; flex-direction:column; min-width:0; overflow:hidden;">
                    <span style="font-weight:500; font-size:14px; color:var(--text-primary); text-overflow:ellipsis; overflow:hidden; white-space:nowrap;"><bdi>${this.escapeHTML(u.name)}</bdi></span>
                    <span style="font-size:12px; color:var(--text-secondary); text-overflow:ellipsis; overflow:hidden; white-space:nowrap;"><bdi dir="ltr">@${this.escapeHTML(u.username)}</bdi></span>
                </div>
            `;
        }
        const headerBadge = document.getElementById('header-user-badge');
        if (headerBadge) {
            headerBadge.className = `user-badge user-role-${this.escapeHTML(u.role)} flex-gap-12`;
            headerBadge.innerHTML = `
                ${this.renderAvatar(u, 'avatar-sm')}
                <span><bdi>${this.escapeHTML(u.name)}</bdi> (${this.escapeHTML(i18n.t(u.role))})</span>
            `;
        }
    },

    refreshSidebarMenu() {
        this.ALL_SCREEN_KEYS.forEach(key => {
            const el = document.getElementById(`menu-${key}`);
            if (el) {
                el.style.display = this.hasScreenPermission(key) ? 'block' : 'none';
            }
        });
    },

    setupInactivityTracker() {
        this.state.lastActivity = Date.now();

        const resetActivity = () => {
            this.state.lastActivity = Date.now();
        };

        const events = ['mousemove', 'mousedown', 'keypress', 'touchstart', 'scroll', 'click'];
        events.forEach(name => {
            document.addEventListener(name, resetActivity, { passive: true });
        });

        if (this.state.inactivityInterval) {
            clearInterval(this.state.inactivityInterval);
        }

        this.state.inactivityInterval = setInterval(() => {
            if (this.state.currentUser) {
                const elapsedMs = Date.now() - this.state.lastActivity;
                const timeoutMs = 15 * 60 * 1000; // 15 minutes
                if (elapsedMs > timeoutMs) {
                    this.showLoginPortal();
                    this.showToast(i18n.t('session_expired_inactivity'), 'warning');
                }
            }
        }, 5000);
    },

    // --- Global Event Listeners ---
    setupGlobalEventListeners() {
        if (this.state.globalListenersSetup) return;
        this.state.globalListenersSetup = true;

        // Language Toggle dropdown using robust document event delegation
        document.addEventListener('click', (e) => {
            const langBtn = document.getElementById('lang-btn');
            const langDropdown = document.getElementById('lang-dropdown');
            if (langBtn && langDropdown) {
                if (langBtn.contains(e.target)) {
                    langDropdown.style.display = langDropdown.style.display === 'flex' ? 'none' : 'flex';
                } else if (!langDropdown.contains(e.target)) {
                    langDropdown.style.display = 'none';
                }
            }
        });

        // Modal closures when clicking backdrop using dynamic delegation
        document.addEventListener('click', (e) => {
            if (e.target.classList.contains('modal-backdrop')) {
                e.target.style.display = 'none';
                if (e.target.id === 'task-completion-modal') {
                    this.stopActiveWorkerTimerDisplay();
                }
            }
        });
    },

    setAppLanguage(lang) {
        i18n.setLanguage(lang);
        if (this.state.currentUser) {
            API.updateProfileLanguage(lang).catch(err => console.error(err));

            // Update the user badge role translation in the header
            const headerBadgeSpan = document.querySelector('#header-user-badge span');
            if (headerBadgeSpan) {
                headerBadgeSpan.textContent = `${this.state.currentUser.name} (${i18n.t(this.state.currentUser.role)})`;
            }
        }

        // Update the language button text
        const langBtn = document.getElementById('lang-btn');
        if (langBtn) {
            langBtn.innerHTML = `${Icons.globe(15)}<span>${lang.toUpperCase()}</span>`;
        }

        // Explicitly close the dropdown menu
        const langDropdown = document.getElementById('lang-dropdown');
        if (langDropdown) {
            langDropdown.style.display = 'none';
        }

        // Re-render current view to swap translatable keys (only when logged in)
        if (this.state.currentUser) {
            this.renderCurrentView();
        }
    },

    async handleLogout() {
        await API.logout();
        this.showLoginPortal();
    },

    // --- Auth Screens Management ---
    showLoginPortal() {
        if (this.state.clockInterval) {
            clearInterval(this.state.clockInterval);
            this.state.clockInterval = null;
        }
        this.stopActiveWorkerTimerDisplay();
        this.state.currentUser = null;
        API.clearSession();
        // Clear remembered view so next login starts fresh at dashboard
        localStorage.removeItem('sms_last_view');

        const root = document.getElementById('app-root');
        root.innerHTML = `
            <div class="login-container">
                <div class="glass-panel login-card">
                    <div class="login-top-controls">
                        <button type="button" class="icon-btn" id="theme-toggle-btn" onclick="App.toggleTheme()" aria-label="Toggle theme"></button>
                        <div class="lang-selector">
                            <button type="button" class="lang-btn" id="lang-btn">
                                ${Icons.globe(15)}<span>${i18n.currentLang.toUpperCase()}</span>
                            </button>
                            <div class="lang-dropdown" id="lang-dropdown">
                                <div class="lang-option" onclick="App.setAppLanguage('en')">English</div>
                                <div class="lang-option" onclick="App.setAppLanguage('fr')">Français</div>
                                <div class="lang-option" onclick="App.setAppLanguage('ar')">العربية</div>
                            </div>
                        </div>
                    </div>
                    <div class="login-header">
                        <img src="/static/img/logo-dark.webp?v=2.9.2" alt="iSHM" class="brand-logo-login brand-logo-dark">
                        <img src="/static/img/logo-light.webp?v=2.9.2" alt="iSHM" class="brand-logo-login brand-logo-light">
                        <h2 data-i18n="login_title">Facility Access Portal</h2>
                        <p data-i18n="app_subtitle" style="color: var(--text-secondary); font-size: 13px; margin-top: 4px;">Industrial Operations & Traceability</p>
                    </div>
                    
                    <!-- Standard credentials form -->
                    <form id="login-form-credentials" onsubmit="App.handleCredentialsLogin(event)">
                        <div class="form-group">
                            <label data-i18n="username">Username</label>
                            <input type="text" id="login-username" class="form-control" dir="ltr" data-i18n-placeholder="username" placeholder="Username" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="password">Password</label>
                            <input type="password" id="login-password" class="form-control" data-i18n-placeholder="password" placeholder="Password" required>
                        </div>
                        <button type="submit" class="btn btn-primary" style="width: 100%; margin-top: 8px;" data-i18n="btn_login">Login</button>
                    </form>
                    
                    <div style="text-align: center; margin-top: 20px;">
                        <a href="#" class="sidebar-link" style="display: inline-flex; font-size: 13px;" data-i18n="forgot_password" onclick="App.showRecoveryModal()">Forgot password?</a>
                    </div>
                </div>
            </div>
            
            <div id="toast-container" class="toast-container"></div>

            <!-- Account Recovery modal (Clean step-by-step flow) -->
            <div class="modal-backdrop" id="recovery-modal" style="display: none;">
                <div class="glass-panel modal-content" style="max-width: 460px;">
                    <div class="modal-header">
                        <h3 data-i18n="recovery_title">Account Recovery</h3>
                        <button class="modal-close" onclick="document.getElementById('recovery-modal').style.display='none'">&times;</button>
                    </div>

                    <!-- Step 1 (Default): Request 6-digit OTP via Gmail / WhatsApp -->
                    <div id="recovery-step-coordinator">
                        <form onsubmit="App.handleCoordinatorSendOtp(event)">
                            <div class="form-group">
                                <label data-i18n="coord_recovery_id_label">Username or Gmail</label>
                                <input type="text" id="coord-rec-identifier" class="form-control" dir="ltr" required placeholder="username / name@gmail.com">
                            </div>
                            <div class="form-group">
                                <label data-i18n="coord_recovery_channel_label">Send 6-Digit Code Via</label>
                                <select id="coord-rec-channel" class="form-control">
                                    <option value="both" data-i18n="coord_recovery_both">Gmail &amp; WhatsApp</option>
                                    <option value="email" data-i18n="coord_recovery_email">Gmail only</option>
                                    <option value="whatsapp" data-i18n="coord_recovery_whatsapp">WhatsApp only</option>
                                </select>
                            </div>
                            <button type="submit" class="btn btn-primary" style="width:100%; margin-top:4px;" data-i18n="btn_send_otp">Send 6-Digit Code</button>
                        </form>
                        <div style="display:flex; flex-direction:column; align-items:center; gap:8px; margin-top:16px;">
                            <a href="#" class="sidebar-link" style="display:inline-flex; font-size:13px;" data-i18n="recovery_have_otp" onclick="App.toggleRecoveryStep('coordinator-reset')">Already have a 6-digit code?</a>
                            <a href="#" class="sidebar-link" style="display:inline-flex; font-size:12px; color:var(--text-muted);" data-i18n="recovery_use_manual" onclick="App.toggleRecoveryStep('request')">Use manual admin reset code</a>
                        </div>
                    </div>

                    <!-- Step 2: Enter 6-digit OTP & New Password -->
                    <div id="recovery-step-coordinator-reset" style="display: none;">
                        <p style="margin-bottom:14px; font-size:13px; color:var(--text-secondary); line-height:1.5;" data-i18n="recovery_otp_prompt">Enter the 6-digit code sent to your Gmail or WhatsApp and set a new password.</p>
                        <form onsubmit="App.handleCoordinatorResetPassword(event)">
                            <div class="form-group">
                                <label data-i18n="coord_recovery_id_label">Username or Gmail</label>
                                <input type="text" id="coord-rec-identifier-confirm" class="form-control" dir="ltr" required placeholder="username / name@gmail.com">
                            </div>
                            <div class="form-group">
                                <label data-i18n="otp_code_label">6-Digit Verification Code</label>
                                <input type="text" id="coord-rec-otp" class="form-control mono-num" dir="ltr" inputmode="numeric" maxlength="6" required placeholder="000000">
                            </div>
                            <div class="form-group">
                                <label data-i18n="new_password">New Password</label>
                                <input type="password" id="coord-rec-new-pwd" class="form-control" minlength="8" required>
                            </div>
                            <div class="form-group">
                                <label data-i18n="confirm_new_password">Confirm New Password</label>
                                <input type="password" id="coord-rec-confirm-pwd" class="form-control" minlength="8" required>
                            </div>
                            <button type="submit" class="btn btn-primary" style="width:100%; margin-top:4px;" data-i18n="btn_reset_password">Reset Password</button>
                        </form>
                        <div style="text-align:center; margin-top:14px;">
                            <a href="#" class="sidebar-link" style="display:inline-flex; font-size:13px;" data-i18n="recovery_back_resend" onclick="App.toggleRecoveryStep('coordinator')">Back / Resend code</a>
                        </div>
                    </div>
                    
                    <!-- Manual Reset Step 1: Submit Reset Request -->
                    <div id="recovery-step-request" style="display: none;">
                        <form onsubmit="App.handleRequestReset(event)">
                            <div class="form-group">
                                <label data-i18n="username">Username</label>
                                <input type="text" id="recover-req-username" class="form-control" dir="ltr" required data-i18n-placeholder="recovery_username_placeholder" placeholder="Username">
                            </div>
                            <div class="form-group">
                                <label data-i18n="name_label">Full Name</label>
                                <input type="text" id="recover-req-name" class="form-control" required data-i18n-placeholder="recovery_name_placeholder" placeholder="Full Name">
                            </div>
                            <button type="submit" class="btn btn-primary" style="width: 100%; margin-top: 12px;" data-i18n="btn_submit_request">Submit Reset Request</button>
                            <div style="display:flex; flex-direction:column; align-items:center; gap:8px; margin-top: 16px;">
                                <a href="#" class="sidebar-link" style="display:inline-flex; font-size: 13px;" data-i18n="btn_have_reset_code" onclick="App.toggleRecoveryStep('verify')">I have a Reset Code</a>
                                <a href="#" class="sidebar-link" style="display:inline-flex; font-size: 12px; color:var(--text-muted);" data-i18n="recovery_use_otp" onclick="App.toggleRecoveryStep('coordinator')">Use Gmail / WhatsApp code instead</a>
                            </div>
                        </form>
                    </div>

                    <!-- Step 2: Verify Reset Code -->
                    <div id="recovery-step-verify" style="display: none;">
                        <form onsubmit="App.handleVerifyRecovery(event)">
                            <div class="form-group">
                                <label data-i18n="username">Username</label>
                                <input type="text" id="recover-username" class="form-control" dir="ltr" required data-i18n-placeholder="recovery_username_placeholder" placeholder="Username">
                            </div>
                            <div class="form-group">
                                <label data-i18n="name_label">Full Name</label>
                                <input type="text" id="recover-name" class="form-control" required data-i18n-placeholder="recovery_name_placeholder" placeholder="Full Name">
                            </div>
                            <div class="form-group">
                                <label data-i18n="reset_code_label">Reset Code</label>
                                <input type="text" id="recover-reset-code" class="form-control mono-num" dir="ltr" required data-i18n-placeholder="reset_code_placeholder">
                            </div>
                            <button type="submit" class="btn btn-primary" style="width: 100%; margin-top: 12px;" data-i18n="btn_verify">Verify Identity</button>
                            <div style="text-align: center; margin-top: 16px;">
                                <a href="#" class="sidebar-link" style="display:inline-flex; font-size: 14px;" data-i18n="btn_request_reset_form" onclick="App.toggleRecoveryStep('request')">Request Reset Code</a>
                            </div>
                        </form>
                    </div>
                    


                    <!-- Step 3 (Password Reset): Reset Form -->
                    <div id="recovery-step-password" style="display: none;">
                        <p style="margin-bottom: 12px; color: var(--text-secondary);" data-i18n="recovery_reset_prompt">Identity verified! Please enter a new password.</p>
                        <form onsubmit="App.handleResetPassword(event)">
                            <div class="form-group">
                                <label data-i18n="new_password">New Password</label>
                                <input type="password" id="recover-new-password" class="form-control" required>
                            </div>
                            <div class="form-group">
                                <label data-i18n="confirm_new_password">Confirm New Password</label>
                                <input type="password" id="recover-confirm-password" class="form-control" required>
                            </div>
                            <button type="submit" class="btn btn-primary" style="width: 100%; margin-top: 12px;" data-i18n="btn_reset_password">Reset Password</button>
                        </form>
                    </div>
                </div>
            </div>
        `;
        i18n.translateDOM();
        this.updateThemeToggleIcon();
    },


    async handleCredentialsLogin(e) {
        e.preventDefault();
        const username = document.getElementById('login-username').value;
        const password = document.getElementById('login-password').value;
        try {
            const data = await API.login(username, password);
            this.state.currentUser = data.user;
            i18n.setLanguage(data.user.language || 'en');
            this.showAppLayout();
        } catch (err) {
            this.showToast(i18n.t('login_failed'), 'error');
        }
    },

    async handleCoordinatorSendOtp(e) {
        e.preventDefault();
        const identifier = (document.getElementById('coord-rec-identifier')?.value || '').trim();
        const channel = document.getElementById('coord-rec-channel')?.value || 'both';
        if (!identifier) return;
        try {
            const res = await API.coordinatorForgotPassword(identifier, channel);
            this.showToast(res.message || i18n.t('toast_otp_sent'), 'success');
            this.toggleRecoveryStep('coordinator-reset');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleCoordinatorResetPassword(e) {
        e.preventDefault();
        const identifier = (
            document.getElementById('coord-rec-identifier-confirm')?.value ||
            document.getElementById('coord-rec-identifier')?.value ||
            ''
        ).trim();
        const otp = (document.getElementById('coord-rec-otp')?.value || '').trim();
        const pwd = document.getElementById('coord-rec-new-pwd')?.value || '';
        const confirmPwd = document.getElementById('coord-rec-confirm-pwd')?.value || '';

        if (!identifier) {
            this.showToast(i18n.t('toast_enter_coord_id'), 'warning');
            return;
        }
        if (pwd.length < 8) {
            this.showToast(i18n.t('toast_password_min_8'), 'error');
            return;
        }
        if (pwd !== confirmPwd) {
            this.showToast(i18n.t('password_confirm_error'), 'error');
            return;
        }
        try {
            const res = await API.coordinatorResetPassword(identifier, otp, pwd);
            this.showToast(res.message || i18n.t('password_reset_success'), 'success');
            document.getElementById('recovery-modal').style.display = 'none';
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },



    showRecoveryModal() {
        document.getElementById('recovery-modal').style.display = 'flex';
        this.toggleRecoveryStep('coordinator');

        // Clear all fields
        ['coord-rec-identifier', 'coord-rec-identifier-confirm', 'coord-rec-otp',
         'coord-rec-new-pwd', 'coord-rec-confirm-pwd', 'recover-req-username',
         'recover-req-name', 'recover-username', 'recover-name',
         'recover-reset-code', 'recover-new-password', 'recover-confirm-password'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.value = '';
        });
        i18n.translateDOM();
    },

    toggleRecoveryStep(step) {
        const req = document.getElementById('recovery-step-request');
        const ver = document.getElementById('recovery-step-verify');
        const pwd = document.getElementById('recovery-step-password');
        const coord = document.getElementById('recovery-step-coordinator');
        const coordReset = document.getElementById('recovery-step-coordinator-reset');

        [req, ver, pwd, coord, coordReset].forEach(el => {
            if (el) el.style.display = 'none';
        });

        if (step === 'coordinator') {
            if (coord) coord.style.display = 'block';
        } else if (step === 'coordinator-reset') {
            if (coordReset) coordReset.style.display = 'block';
            const srcId = (document.getElementById('coord-rec-identifier')?.value || '').trim();
            const dstEl = document.getElementById('coord-rec-identifier-confirm');
            if (dstEl && srcId && !dstEl.value) dstEl.value = srcId;
        } else if (step === 'request') {
            if (req) req.style.display = 'block';
        } else if (step === 'verify') {
            if (ver) ver.style.display = 'block';
            const reqUser = document.getElementById('recover-req-username').value;
            const reqName = document.getElementById('recover-req-name').value;
            if (reqUser) document.getElementById('recover-username').value = reqUser;
            if (reqName) document.getElementById('recover-name').value = reqName;
        }
        i18n.translateDOM();
    },

    async handleRequestReset(e) {
        e.preventDefault();
        const username = document.getElementById('recover-req-username').value;
        const name = document.getElementById('recover-req-name').value;

        try {
            const res = await API.requestReset(username, name);
            this.showToast(i18n.t('request_success_message'), 'success');
            this.toggleRecoveryStep('verify');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleVerifyRecovery(e) {
        e.preventDefault();
        const username = document.getElementById('recover-username').value;
        const name = document.getElementById('recover-name').value;
        const resetCode = document.getElementById('recover-reset-code').value;

        try {
            const res = await API.recoverAccount(username, name, resetCode);
            if (res.requires_reset) {
                document.getElementById('recovery-step-verify').style.display = 'none';
                document.getElementById('recovery-step-password').style.display = 'block';
            }
        } catch (err) {
            console.error("Recovery verification error:", err);
            this.showToast(i18n.t('invalid_reset_code_error'), 'error');
        }
    },

    async handleResetPassword(e) {
        e.preventDefault();
        const username = document.getElementById('recover-username').value;
        const name = document.getElementById('recover-name').value;
        const resetCode = document.getElementById('recover-reset-code').value;
        const newPassword = document.getElementById('recover-new-password').value;
        const confirmPassword = document.getElementById('recover-confirm-password').value;

        if (newPassword !== confirmPassword) {
            this.showToast(i18n.t('password_confirm_error'), 'error');
            return;
        }

        try {
            await API.resetPassword(username, name, resetCode, newPassword);
            this.showToast(i18n.t('password_reset_success'), 'success');
            document.getElementById('recovery-modal').style.display = 'none';
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    // --- Main Layout ---
    showAppLayout(resetView = true) {
        const root = document.getElementById('app-root');
        root.innerHTML = `
            <div class="app-container">
                <!-- Sidebar Overlay for mobile -->
                <div class="sidebar-overlay" id="sidebar-overlay" onclick="App.closeSidebar()"></div>

                <!-- Sidebar Menu -->
                <aside class="sidebar" id="app-sidebar">
                    <div class="sidebar-brand">
                        <img src="/static/img/icon-sidebar.webp?v=2.9.2" alt="iSHM" class="brand-logo-sidebar">
                        <h2 data-i18n="app_title">Sanitation System</h2>
                    </div>

                    <!-- Sidebar User Profile Details -->
                    <div class="sidebar-user-section">
                        <div id="sidebar-user-section" style="display:flex; align-items:center; gap:10px; min-width:0; width:100%;">
                            ${this.renderAvatar(this.state.currentUser, 'avatar-sm')}
                            <div style="display:flex; flex-direction:column; overflow:hidden;">
                                <span style="font-weight:500; font-size:14px; color:var(--text-primary); text-overflow:ellipsis; overflow:hidden; white-space:nowrap;"><bdi>${this.escapeHTML(this.state.currentUser.name)}</bdi></span>
                                <span style="font-size:12px; color:var(--text-secondary); text-overflow:ellipsis; overflow:hidden; white-space:nowrap;"><bdi dir="ltr">@${this.escapeHTML(this.state.currentUser.username)}</bdi></span>
                            </div>
                        </div>
                    </div>
                    
                    <ul class="sidebar-menu">
                        <li id="menu-dashboard">
                            <a class="sidebar-link active" id="nav-dashboard" onclick="App.switchView('dashboard')">
                                ${Icons.dashboard(16)}<span data-i18n="nav_dashboard">Dashboard</span>
                            </a>
                        </li>
                        <li id="menu-tasks">
                            <a class="sidebar-link" id="nav-tasks" onclick="App.switchView('tasks')">
                                ${Icons.tasks(16)}<span data-i18n="nav_tasks">Sanitation Tasks</span>
                            </a>
                        </li>
                        <li id="menu-inventory" style="display: none;">
                            <a class="sidebar-link" id="nav-inventory" onclick="App.switchView('inventory')">
                                ${Icons.inventory(16)}<span data-i18n="nav_inventory">Inventory Stock</span>
                            </a>
                        </li>
                        <li id="menu-protocols" style="display: none;">
                            <a class="sidebar-link" id="nav-protocols" onclick="App.switchView('protocols')">
                                ${Icons.protocols(16)}<span data-i18n="nav_protocols">Sanitation Protocols</span>
                            </a>
                        </li>
                        <li id="menu-facility" style="display: none;">
                            <a class="sidebar-link" id="nav-facility" onclick="App.switchView('facility')">
                                ${Icons.facility(16)}<span data-i18n="nav_facility">Facility Hierarchy</span>
                            </a>
                        </li>
                        <li id="menu-users" style="display: none;">
                            <a class="sidebar-link" id="nav-users" onclick="App.switchView('users')">
                                ${Icons.users(16)}<span data-i18n="nav_users">User Accounts</span>
                            </a>
                        </li>
                        <li id="menu-audit" style="display: none;">
                            <a class="sidebar-link" id="nav-audit" onclick="App.switchView('audit')">
                                ${Icons.audit(16)}<span data-i18n="nav_audit">Audit Trail</span>
                            </a>
                        </li>
                        <li id="menu-reports" style="display: none;">
                            <a class="sidebar-link" id="nav-reports" onclick="App.switchView('reports')">
                                ${Icons.reports(16)}<span data-i18n="nav_reports">Reports & Analytics</span>
                            </a>
                        </li>
                        <li id="menu-waha" style="display: none;">
                            <a class="sidebar-link" id="nav-waha" onclick="App.switchView('waha')">
                                ${Icons.messageSquare(16)}<span data-i18n="nav_waha">WhatsApp (WAHA)</span>
                            </a>
                        </li>
                    </ul>
                    
                    <div class="sidebar-footer">
                        <a class="sidebar-link" id="nav-profile" onclick="App.openMyProfileModal()">
                            ${Icons.user(16)}<span data-i18n="menu_profile">My Profile</span>
                        </a>
                        <a class="sidebar-link" onclick="App.handleLogout()">
                            ${Icons.logout(16)}<span data-i18n="nav_logout">Logout</span>
                        </a>
                    </div>
                </aside>
                
                <!-- Main Content Area -->
                <main class="main-content">
                    <header class="header-bar">
                        <div class="flex-gap-12">
                            <!-- Mobile Menu Toggle -->
                            <button class="menu-toggle-btn" id="menu-toggle-btn" onclick="App.toggleSidebar()" aria-label="Menu">${Icons.menu(18)}</button>
                            <h1 id="view-title">Dashboard</h1>
                        </div>
                        <div class="header-user-info">
                            <!-- Dynamic Local Network Clock -->
                            <div id="live-clock"></div>
                            
                            <!-- Role Badge -->
                            <div class="user-badge user-role-${this.escapeHTML(this.state.currentUser.role)} flex-gap-12" id="header-user-badge">
                                ${this.renderAvatar(this.state.currentUser, 'avatar-sm')}
                                <span><bdi>${this.escapeHTML(this.state.currentUser.name)}</bdi> (${this.escapeHTML(i18n.t(this.state.currentUser.role))})</span>
                            </div>

                            <!-- Theme Switcher (Dark / Light) -->
                            <button type="button" class="icon-btn" id="theme-toggle-btn" onclick="App.toggleTheme()" aria-label="Toggle theme"></button>
                            
                            <!-- Language Dropdown selector -->
                            <div class="lang-selector">
                                <button class="lang-btn" id="lang-btn">
                                    ${Icons.globe(15)}<span>${i18n.currentLang.toUpperCase()}</span>
                                </button>
                                <div class="lang-dropdown" id="lang-dropdown">
                                    <div class="lang-option" onclick="App.setAppLanguage('en')">English</div>
                                    <div class="lang-option" onclick="App.setAppLanguage('fr')">Français</div>
                                    <div class="lang-option" onclick="App.setAppLanguage('ar')">العربية</div>
                                </div>
                            </div>
                        </div>
                    </header>
                    
                    <!-- Dynamic view content -->
                    <div id="view-content"></div>
                </main>
            </div>
            
            <div id="toast-container" class="toast-container"></div>
            
            <!-- My Profile Modal -->
            <div class="modal-backdrop" id="profile-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="menu_profile">My Profile</h3>
                        <button class="modal-close" onclick="document.getElementById('profile-modal').style.display='none'">&times;</button>
                    </div>
                    <form onsubmit="App.handleUpdateProfile(event)">
                        <div class="form-group" style="display:flex; flex-direction:column; align-items:center; gap:12px; margin-top:8px; margin-bottom:20px;">
                            <div id="profile-avatar-container"></div>
                            <div class="photo-uploader-box" style="width:100%; max-width:200px; min-height:48px; padding:8px 12px;" onclick="document.getElementById('profile-file').click()">
                                <span style="font-size:12px;" data-i18n="change_profile_img">Change Photo</span>
                            </div>
                            <input type="file" id="profile-file" style="display:none;" accept="image/*" onchange="App.handleUserPhotoUpload(this, 'profile-avatar-container', 'profile-photo-data')">
                            <input type="hidden" id="profile-photo-data">
                        </div>
                        <div class="form-group">
                            <label data-i18n="name_label">Full Name</label>
                            <input type="text" id="profile-name" class="form-control" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="username">Username</label>
                            <input type="text" id="profile-username" class="form-control" dir="ltr" required>
                        </div>
                        <div class="form-grid-2">
                            <div class="form-group">
                                <label data-i18n="phone_label">WhatsApp Phone</label>
                                <input type="tel" id="profile-phone" class="form-control" dir="ltr" placeholder="+212600000000">
                            </div>
                            <div class="form-group">
                                <label data-i18n="email_label">Recovery Email (Gmail)</label>
                                <input type="email" id="profile-email" class="form-control" dir="ltr" placeholder="name@gmail.com">
                            </div>
                        </div>
                        <div class="form-group">
                            <label data-i18n="new_password_optional_label">New Password (leave blank to keep current)</label>
                            <input type="password" id="profile-password" class="form-control" data-i18n-placeholder="new_password_placeholder" placeholder="New password">
                        </div>
                        <div class="form-group">
                            <label data-i18n="confirm_password">Confirm New Password</label>
                            <input type="password" id="profile-confirm-password" class="form-control" data-i18n-placeholder="confirm_password_placeholder" placeholder="Confirm new password">
                        </div>
                        <button type="submit" class="btn btn-primary" style="width:100%;" data-i18n="btn_save">Save Changes</button>
                    </form>

                    <!-- Coordinator Gmail SMTP Recovery Setup -->
                    <div id="coordinator-smtp-section" style="display:none; margin-top:24px; padding-top:20px; border-top:1px solid var(--border-color);">
                        <h4 data-i18n="smtp_title" style="margin-bottom:4px;">Coordinator Gmail Recovery (SMTP)</h4>
                        <p data-i18n="smtp_desc" style="color:var(--text-secondary); font-size:12px; margin-bottom:14px;">Configure a Gmail App Password (Google Account → Security → App Passwords) so the Coordinator can receive a 6-digit recovery code by email.</p>
                        <form onsubmit="App.handleSaveEmailSettings(event)">
                            <div class="form-group">
                                <label class="step-checklist-item" style="margin:0;">
                                    <input type="checkbox" id="smtp-enabled" class="step-checklist-checkbox">
                                    <span data-i18n="smtp_enable" style="color:var(--text-primary);">Enable Gmail recovery codes</span>
                                </label>
                            </div>
                            <div class="form-group">
                                <label data-i18n="smtp_email_label">Gmail Address</label>
                                <input type="email" id="smtp-email" class="form-control" dir="ltr" placeholder="name@gmail.com">
                            </div>
                            <div class="form-group">
                                <label data-i18n="smtp_password_label">Gmail App Password (16 chars)</label>
                                <input type="password" id="smtp-password" class="form-control" dir="ltr" placeholder="xxxx xxxx xxxx xxxx">
                            </div>
                            <div style="display:flex; gap:8px; flex-wrap:wrap;">
                                <button type="submit" class="btn btn-primary btn-sm" data-i18n="smtp_btn_save">Save Gmail Settings</button>
                                <button type="button" class="btn btn-secondary btn-sm" onclick="App.handleSendTestEmail()" data-i18n="smtp_btn_test">Send Test Email</button>
                            </div>
                        </form>
                    </div>
                </div>
            </div>

            <!-- Task Details Modal -->
            <div class="modal-backdrop" id="task-details-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="task_details_title">Sanitation Task Details</h3>
                        <button class="modal-close" onclick="document.getElementById('task-details-modal').style.display='none'">&times;</button>
                    </div>
                    <div>
                        <!-- Photos before and after -->
                        <div class="grid-2 form-group">
                            <div>
                                <label data-i18n="upload_before">Photo Before</label>
                                <div style="position:relative; width:100%; height:150px; background:var(--bg-deep); border:1px solid var(--border-color); border-radius:10px; overflow:hidden;">
                                    <img id="details-preview-before" style="width:100%; height:100%; object-fit:cover;">
                                </div>
                            </div>
                            <div>
                                <label data-i18n="upload_after">Photo After</label>
                                <div style="position:relative; width:100%; height:150px; background:var(--bg-deep); border:1px solid var(--border-color); border-radius:10px; overflow:hidden;">
                                    <img id="details-preview-after" style="width:100%; height:100%; object-fit:cover;">
                                </div>
                            </div>
                        </div>
                        
                        <!-- Material consumption -->
                        <div class="form-group">
                            <label style="font-weight:700;" data-i18n="recorded_consumptions">Quantities Consumed</label>
                            <div id="details-consumptions-list" style="font-size:14px; background:var(--bg-raised); border:1px solid var(--border-color); padding:12px; border-radius:10px;"></div>
                        </div>
                        
                        <!-- Worker comments -->
                        <div class="form-group">
                            <label style="font-weight:700;" data-i18n="task_notes">Comments / Observations</label>
                            <div id="details-worker-notes" style="font-size:14px; background:var(--bg-raised); border:1px solid var(--border-color); padding:12px; border-radius:10px; min-height:40px;"></div>
                        </div>
                        
                        <!-- Rejection Reason -->
                        <div class="form-group" id="details-rejection-container" style="display:none;">
                            <label style="font-weight:700; color:var(--danger);" data-i18n="rejection_reason">Rejection Reason</label>
                            <div id="details-reject-reason" style="font-size:14px; background:var(--danger-glow); border: 1px solid var(--danger); padding:12px; border-radius:10px; min-height:40px; color: var(--text-primary);"></div>
                        </div>

                        <div style="display:flex; justify-content:flex-end; margin-top:20px;">
                            <button type="button" class="btn btn-secondary" onclick="document.getElementById('task-details-modal').style.display='none'" data-i18n="btn_close">Close</button>
                        </div>
                    </div>
                </div>
            </div>

            <!-- Task Start Dialog Modal -->
            <div class="modal-backdrop" id="task-start-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="start_work_title">Start Sanitation Work</h3>
                        <button class="modal-close" onclick="App.closeTaskStartModal()">&times;</button>
                    </div>
                    <form onsubmit="App.handleSubmitTaskStart(event)">
                        <input type="hidden" id="start-task-id">
                        <div class="form-group">
                            <label data-i18n="upload_before_desc">Take or upload a photo of the area/machine BEFORE starting work</label>
                            <div class="photo-uploader-box" onclick="document.getElementById('file-before-start').click()">
                                ${Icons.camera(20)}
                                <span style="font-size:12px;" data-i18n="upload_before">Upload Photo</span>
                                <img id="preview-before-start" class="photo-preview-img" style="display:none;">
                            </div>
                            <input type="file" id="file-before-start" style="display:none;" accept="image/*" capture="environment" onchange="App.handlePhotoUpload(this, 'preview-before-start', 'data-before-start')">
                            <input type="hidden" id="data-before-start">
                        </div>
                        <button type="submit" class="btn btn-primary" style="width:100%;" data-i18n="btn_start_confirm">Start Work & Log Photo</button>
                    </form>
                </div>
            </div>
        `;

        // Start clocks & theme icon
        this.startLiveClock();
        this.updateThemeToggleIcon();

        // Show/hide menu based on per-user screen permissions (or role defaults)
        const role = this.state.currentUser.role;
        this.ALL_SCREEN_KEYS.forEach(key => {
            const el = document.getElementById(`menu-${key}`);
            if (el) {
                el.style.display = this.hasScreenPermission(key) ? 'block' : 'none';
            }
        });

        // Set language
        i18n.setLanguage(i18n.currentLang);

        // Display first permitted view on login
        if (resetView) {
            if (role === 'worker' && this.hasScreenPermission('tasks')) {
                this.switchView('tasks');
            } else if (this.hasScreenPermission('dashboard')) {
                this.switchView('dashboard');
            } else {
                const firstAllowed = this.ALL_SCREEN_KEYS.find(k => this.hasScreenPermission(k)) || 'tasks';
                this.switchView(firstAllowed);
            }
        }

        // Re-setup global event list because DOM was replaced
        this.setupGlobalEventListeners();
    },

    startLiveClock() {
        if (this.state.clockInterval) {
            clearInterval(this.state.clockInterval);
        }
        const updateClock = () => {
            const clockEl = document.getElementById('live-clock');
            if (clockEl) {
                const now = new Date();
                clockEl.textContent = now.toLocaleDateString(i18n.currentLang, {
                    weekday: 'short', year: 'numeric', month: 'short', day: 'numeric',
                    hour: '2-digit', minute: '2-digit', second: '2-digit'
                });
            }
        };
        updateClock();
        this.state.clockInterval = setInterval(updateClock, 1000);
    },

    ALL_SCREEN_KEYS: ['dashboard', 'tasks', 'inventory', 'protocols', 'facility', 'users', 'audit', 'reports', 'waha'],

    DEFAULT_ROLE_PERMISSIONS: {
        coordinator: ['dashboard', 'tasks', 'inventory', 'protocols', 'facility', 'users', 'audit', 'reports', 'waha'],
        supervisor: ['dashboard', 'tasks', 'inventory', 'protocols', 'facility', 'reports'],
        worker: ['tasks'],
        validator: ['dashboard', 'tasks'],
    },

    hasScreenPermission(viewName) {
        const user = this.state.currentUser;
        if (!user) return false;
        if (user.role === 'coordinator') return true;
        if (Array.isArray(user.permissions)) {
            return user.permissions.includes(viewName);
        }
        const defaults = this.DEFAULT_ROLE_PERMISSIONS[user.role] || ['tasks'];
        return defaults.includes(viewName);
    },

    renderPermissionsCheckboxes(prefix, selectedList) {
        const set = new Set(selectedList || []);
        return this.ALL_SCREEN_KEYS.map(key => `
            <label class="step-checklist-item" style="margin:0;">
                <input type="checkbox" class="step-checklist-checkbox" data-perm-prefix="${prefix}" value="${key}" ${set.has(key) ? 'checked' : ''}>
                <span data-i18n="nav_${key}" style="font-size:13px;">${this.escapeHTML(i18n.t(`nav_${key}`))}</span>
            </label>
        `).join('');
    },

    readPermissionsCheckboxes(prefix) {
        return Array.from(document.querySelectorAll(`input[data-perm-prefix="${prefix}"]:checked`)).map(el => el.value);
    },

    applyRoleDefaultPermissions(prefix, role) {
        const defaults = new Set(this.DEFAULT_ROLE_PERMISSIONS[role] || ['tasks']);
        document.querySelectorAll(`input[data-perm-prefix="${prefix}"]`).forEach(el => {
            el.checked = defaults.has(el.value);
        });
    },

    getLocalizedProtocol(p) {
        const lang = i18n.currentLang || 'en';
        if (lang === 'fr') {
            return {
                name: p.name_fr || p.name || p.name_ar || '',
                description: p.description_fr || p.description || p.description_ar || '',
                steps: (p.steps_fr && p.steps_fr.length) ? p.steps_fr : ((p.steps && p.steps.length) ? p.steps : (p.steps_ar || []))
            };
        }
        if (lang === 'ar') {
            return {
                name: p.name_ar || p.name || p.name_fr || '',
                description: p.description_ar || p.description || p.description_fr || '',
                steps: (p.steps_ar && p.steps_ar.length) ? p.steps_ar : ((p.steps && p.steps.length) ? p.steps : (p.steps_fr || []))
            };
        }
        return {
            name: p.name || p.name_fr || p.name_ar || '',
            description: p.description || p.description_fr || p.description_ar || '',
            steps: (p.steps && p.steps.length) ? p.steps : ((p.steps_fr && p.steps_fr.length) ? p.steps_fr : (p.steps_ar || []))
        };
    },

    getLocalizedTaskProtocol(t) {
        return this.getLocalizedProtocol({
            name: t.protocol_name,
            description: t.protocol_description,
            steps: t.protocol_steps,
            name_fr: t.protocol_name_fr,
            description_fr: t.protocol_description_fr,
            steps_fr: t.protocol_steps_fr,
            name_ar: t.protocol_name_ar,
            description_ar: t.protocol_description_ar,
            steps_ar: t.protocol_steps_ar,
        });
    },

    renderInlineTaskProtocol(t) {
        const lp = this.getLocalizedTaskProtocol(t);
        const stepsHTML = (lp.steps && lp.steps.length > 0)
            ? `<ol style="margin:6px 0 0 0; padding-inline-start:20px; display:flex; flex-direction:column; gap:6px; font-size:13px; color:var(--text-primary);">${lp.steps.map(s => `<li>${this.escapeHTML(s)}</li>`).join('')}</ol>`
            : `<div style="font-size:12px; color:var(--text-muted);" data-i18n="no_steps_defined">${this.escapeHTML(i18n.t('no_steps_defined'))}</div>`;
        const reqsHTML = (t.protocol_requirements && t.protocol_requirements.length > 0)
            ? `<div style="margin-top:12px;">
                    <div style="font-size:12px; font-weight:600; color:var(--text-secondary); margin-bottom:4px; display:flex; align-items:center; gap:6px;">${Icons.flask(13)} <span data-i18n="required_items">Required Chemicals &amp; Materials</span></div>
                    <ul style="margin:0; padding-inline-start:20px; font-size:13px; color:var(--text-secondary); display:flex; flex-direction:column; gap:4px;">
                        ${t.protocol_requirements.map(req => `<li>${this.escapeHTML(req.item_name)}: <b style="color:var(--text-primary);">${req.quantity_required} ${this.escapeHTML(req.unit)}</b></li>`).join('')}
                    </ul>
               </div>`
            : '';

        return `
            <div style="margin-top:14px; padding:14px; border-radius:var(--radius-md); background:var(--bg-raised); border:1px solid var(--border-strong);">
                <div class="flex-between" style="margin-bottom:8px; gap:8px;">
                    <div style="font-size:13px; font-weight:600; color:var(--primary); display:flex; align-items:center; gap:6px;">
                        ${Icons.protocols(14)} <span data-i18n="protocol_col">Sanitation Protocol</span>
                    </div>
                    <span class="mono-num" style="font-size:12px; color:var(--text-secondary); display:inline-flex; align-items:center; gap:4px;">
                        ${Icons.clock(13)} ${t.protocol_duration || 0} <span data-i18n="min_label">mins</span>
                    </span>
                </div>
                ${lp.description ? `<p style="font-size:13px; color:var(--text-secondary); margin:0 0 10px 0; line-height:1.45;">${this.escapeHTML(lp.description)}</p>` : ''}
                <div>
                    <div style="font-size:12px; font-weight:600; color:var(--text-secondary);" data-i18n="steps">Steps</div>
                    ${stepsHTML}
                </div>
                ${reqsHTML}
            </div>
        `;
    },

    // --- Navigation Routing ---
    switchView(viewName) {
        if (!this.hasScreenPermission(viewName)) {
            const fallback = this.ALL_SCREEN_KEYS.find(k => this.hasScreenPermission(k)) || 'tasks';
            if (fallback !== viewName) {
                this.showToast(i18n.t('permission_denied'), 'warning');
                viewName = fallback;
            }
        }
        this.state.currentView = viewName;
        // Remember last view so page reload restores position
        localStorage.setItem('sms_last_view', viewName);

        // Sidebar active link swapping
        document.querySelectorAll('.sidebar-link').forEach(link => link.classList.remove('active'));
        const activeLink = document.getElementById(`nav-${viewName}`);
        if (activeLink) activeLink.classList.add('active');

        // Set Header Title
        const titleEl = document.getElementById('view-title');
        if (titleEl) {
            titleEl.setAttribute('data-i18n', `nav_${viewName}`);
        }

        // Automatically close mobile sidebar on navigation
        this.closeSidebar();

        this.renderCurrentView();
    },

    renderCurrentView() {
        const view = this.state.currentView;
        if (view === 'dashboard') this.renderDashboardView();
        else if (view === 'users') this.renderUsersView();
        else if (view === 'facility') this.renderFacilityView();
        else if (view === 'protocols') this.renderProtocolsView();
        else if (view === 'inventory') this.renderInventoryView();
        else if (view === 'tasks') this.renderTasksView();
        else if (view === 'audit') this.renderAuditView();
        else if (view === 'reports') this.renderReportsView();
        else if (view === 'waha') this.renderWahaView();

        i18n.translateDOM();
    },

    // ==========================================
    // VIEW RENDERERS
    // ==========================================

    // --- 1. Dashboard View ---
    async renderDashboardView() {
        const container = document.getElementById('view-content');
        container.innerHTML = `
            <div style="display:flex; justify-content:center; align-items:center; min-height:200px;">
                <div class="timer-badge">${this.escapeHTML(i18n.t('loading'))}</div>
            </div>
        `;

        try {
            const role = this.state.currentUser.role;

            // Fetch stats if supervisor or coordinator
            if (role === 'coordinator' || role === 'supervisor') {
                const [stats, tasks] = await Promise.all([
                    API.getReports(),
                    API.getTasks()
                ]);

                let approvalRequestsHTML = '';
                if (role === 'coordinator') {
                    // Fetch users to display supervisors pending approval & password reset requests
                    const users = await API.getUsers();
                    const pendingUsers = users.filter(u => !u.is_approved);
                    if (pendingUsers.length > 0) {
                        approvalRequestsHTML += `
                            <div class="glass-panel mb-24">
                                <h3 data-i18n="user_approval_title" style="margin-bottom:16px;">Pending Supervisor Approvals</h3>
                                <div class="table-container">
                                    <table id="pending-approvals-table">
                                        <thead>
                                            <tr>
                                                <th data-i18n="name_label">Name</th>
                                                <th data-i18n="username">Username</th>
                                                <th data-i18n="action">Action</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            ${pendingUsers.map(u => `
                                                <tr>
                                                    <td data-label="${this.escapeHTML(i18n.t('name_label'))}"><bdi>${this.escapeHTML(u.name)}</bdi></td>
                                                    <td data-label="${this.escapeHTML(i18n.t('username'))}"><bdi dir="ltr">${this.escapeHTML(u.username)}</bdi></td>
                                                    <td data-label="${this.escapeHTML(i18n.t('action'))}">
                                                        <div class="flex-gap-12">
                                                            <button class="btn btn-success" style="padding:6px 12px; font-size:12px;" onclick="App.approveSupervisorAccess(${u.id}, true)" data-i18n="btn_approve_user">Approve</button>
                                                            <button class="btn btn-danger" style="padding:6px 12px; font-size:12px;" onclick="App.approveSupervisorAccess(${u.id}, false)" data-i18n="btn_reject_user">Reject</button>
                                                        </div>
                                                    </td>
                                                </tr>
                                            `).join('')}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        `;
                    }

                    const pendingResets = users.filter(u => u.reset_requested === 1);
                    if (pendingResets.length > 0) {
                        approvalRequestsHTML += `
                            <div class="glass-panel mb-24">
                                <h3 data-i18n="pending_resets_title" style="margin-bottom:16px;">Pending Password/PIN Reset Requests</h3>
                                <div class="table-container">
                                    <table id="pending-resets-table">
                                        <thead>
                                            <tr>
                                                <th data-i18n="name_label">Name</th>
                                                <th data-i18n="username">Username</th>
                                                <th data-i18n="action">Action</th>
                                            </tr>
                                        </thead>
                                        <tbody>
                                            ${pendingResets.map(u => `
                                                <tr>
                                                     <td data-label="${this.escapeHTML(i18n.t('name_label'))}">
                                                         <div class="flex-gap-12">
                                                             ${this.renderAvatar(u, 'avatar-sm')}
                                                             <div style="display:flex; flex-direction:column;">
                                                                 <div style="font-weight:600;"><bdi>${this.escapeHTML(u.name)}</bdi></div>
                                                                 <div style="font-size:12px; color:var(--text-secondary);"><span class="user-role-${this.escapeHTML(u.role)}">${this.escapeHTML(i18n.t(u.role))}</span></div>
                                                             </div>
                                                         </div>
                                                     </td>
                                                     <td data-label="${this.escapeHTML(i18n.t('username'))}"><bdi dir="ltr">@${this.escapeHTML(u.username)}</bdi></td>
                                                     <td data-label="${this.escapeHTML(i18n.t('action'))}">
                                                         <button class="btn btn-secondary" style="padding:6px 12px; font-size:12px;" onclick="App.generateResetCodeFromRequest(${u.id})" data-i18n="btn_generate_reset">Reset Code</button>
                                                     </td>
                                                </tr>
                                            `).join('')}
                                        </tbody>
                                    </table>
                                </div>
                            </div>
                        `;
                    }
                }

                // Filter waiting and operating tasks
                const waitingTasks = tasks.filter(t => t.status === 'assigned' || t.status === 'accepted');
                const operatingTasks = tasks.filter(t => t.status === 'in_progress' || t.status === 'pending_validation' || t.status === 'rejected');

                // Tasks Waiting to Start HTML
                let waitingTasksHTML = `
                    <div class="glass-panel mb-24">
                        <h3 data-i18n="tasks_waiting_start" style="margin-bottom:16px;">Tasks Waiting to Start</h3>
                        <div class="table-container">
                            <table id="waiting-tasks-table">
                                <thead>
                                    <tr>
                                        <th data-i18n="protocol_col">Protocol</th>
                                        <th data-i18n="location_col">Area / Machine</th>
                                        <th data-i18n="assignee">Worker</th>
                                        <th data-i18n="status">Status</th>
                                    </tr>
                                </thead>
                                <tbody>
                `;
                if (waitingTasks.length === 0) {
                    waitingTasksHTML += `
                                    <tr>
                                        <td colspan="4" style="text-align:center; color:var(--text-secondary);" data-i18n="no_waiting_tasks">No tasks waiting to start.</td>
                                    </tr>
                    `;
                } else {
                    waitingTasksHTML += waitingTasks.map(t => `
                                    <tr>
                                        <td data-label="${this.escapeHTML(i18n.t('protocol_col'))}" style="font-weight:600;"><bdi>${this.escapeHTML(this.getLocalizedTaskProtocol(t).name)}</bdi></td>
                                        <td data-label="${this.escapeHTML(i18n.t('location_col'))}"><bdi>${this.escapeHTML(t.node_name)}</bdi></td>
                                        <td data-label="${this.escapeHTML(i18n.t('assignee'))}"><bdi>${this.escapeHTML(t.worker_name || '')}</bdi></td>
                                        <td data-label="${this.escapeHTML(i18n.t('status'))}"><span class="status-badge badge-${this.escapeHTML(t.status)}">${this.escapeHTML(i18n.t(`task_status_${t.status}`))}</span></td>
                                    </tr>
                    `).join('');
                }
                waitingTasksHTML += `
                                </tbody>
                            </table>
                        </div>
                    </div>
                `;

                // Tasks in Progress HTML
                let operatingTasksHTML = `
                    <div class="glass-panel mb-24">
                        <h3 data-i18n="tasks_operating" style="margin-bottom:16px;">Tasks in Progress</h3>
                        <div class="table-container">
                            <table id="operating-tasks-table">
                                <thead>
                                    <tr>
                                        <th data-i18n="protocol_col">Protocol</th>
                                        <th data-i18n="location_col">Area / Machine</th>
                                        <th data-i18n="assignee">Worker</th>
                                        <th data-i18n="status">Status</th>
                                        <th data-i18n="task_timer">Duration</th>
                                    </tr>
                                </thead>
                                <tbody>
                `;
                if (operatingTasks.length === 0) {
                    operatingTasksHTML += `
                                    <tr>
                                        <td colspan="5" style="text-align:center; color:var(--text-secondary);" data-i18n="no_operating_tasks">No tasks currently operating.</td>
                                    </tr>
                    `;
                } else {
                    operatingTasksHTML += operatingTasks.map(t => {
                        let elapsedMins = 0;
                        if (t.end_time && t.start_time) {
                            elapsedMins = Math.floor((new Date(t.end_time) - new Date(t.start_time)) / 60000);
                        } else if (t.start_time) {
                            elapsedMins = Math.floor((new Date() - new Date(t.start_time)) / 60000);
                        }
                        const displayElapsed = elapsedMins >= 0 ? `${elapsedMins} ${i18n.t('min_label')}` : `0 ${i18n.t('min_label')}`;
                        return `
                                    <tr>
                                        <td data-label="${this.escapeHTML(i18n.t('protocol_col'))}" style="font-weight:600;"><bdi>${this.escapeHTML(this.getLocalizedTaskProtocol(t).name)}</bdi></td>
                                        <td data-label="${this.escapeHTML(i18n.t('location_col'))}"><bdi>${this.escapeHTML(t.node_name)}</bdi></td>
                                        <td data-label="${this.escapeHTML(i18n.t('assignee'))}"><bdi>${this.escapeHTML(t.worker_name || '')}</bdi></td>
                                        <td data-label="${this.escapeHTML(i18n.t('status'))}"><span class="status-badge badge-${this.escapeHTML(t.status)}">${this.escapeHTML(i18n.t(`task_status_${t.status}`))}</span></td>
                                        <td data-label="${this.escapeHTML(i18n.t('task_timer'))}">
                                            <span class="timer-badge timer-badge-green">
                                                ${Icons.clock(14)} ${this.escapeHTML(displayElapsed)}
                                            </span>
                                        </td>
                                    </tr>
                        `;
                    }).join('');
                }
                operatingTasksHTML += `
                                </tbody>
                            </table>
                        </div>
                    </div>
                `;

                // Filter low stock items
                const lowStockItems = stats.inventory.filter(item => item.stock <= item.min_stock);

                let stockAlertsHTML = '';
                if (lowStockItems.length > 0) {
                    stockAlertsHTML = `
                        <div class="glass-panel" style="border-color: var(--danger);">
                            <div style="display:flex; align-items:center; gap:10px; margin-bottom:16px; color:var(--danger);">
                                ${Icons.alert(18)}
                                <h3 style="color:var(--danger); margin:0;" data-i18n="alert_low_stock">Low Stock Alerts</h3>
                            </div>
                            <div class="table-container">
                                <table id="low-stock-alerts-table">
                                    <thead>
                                        <tr>
                                            <th data-i18n="name_label">Product Name</th>
                                            <th data-i18n="category">Category</th>
                                            <th data-i18n="stock">Current Stock</th>
                                            <th data-i18n="min_stock">Threshold Alert</th>
                                            <th data-i18n="unit">Unit</th>
                                        </tr>
                                    </thead>
                                    <tbody>
                                        ${lowStockItems.map(item => `
                                            <tr>
                                                <td data-label="${this.escapeHTML(i18n.t('name_label'))}" style="font-weight:500; color:var(--danger);"><bdi>${this.escapeHTML(item.name)}</bdi></td>
                                                <td data-label="${this.escapeHTML(i18n.t('category'))}">${this.escapeHTML(i18n.t(item.category))}</td>
                                                <td data-label="${this.escapeHTML(i18n.t('stock'))}" class="text-danger mono-num" style="font-weight:500;">${item.stock}</td>
                                                <td data-label="${this.escapeHTML(i18n.t('min_stock'))}" class="mono-num">${item.min_stock}</td>
                                                <td data-label="${this.escapeHTML(i18n.t('unit'))}">${this.escapeHTML(item.unit)}</td>
                                            </tr>
                                        `).join('')}
                                    </tbody>
                                </table>
                            </div>
                        </div>
                    `;
                } else {
                    stockAlertsHTML = `
                        <div class="glass-panel" style="text-align:center; padding: 32px 24px;">
                            <div style="color:var(--success); margin-bottom:12px;">${Icons.checkCircle(28)}</div>
                            <h3 style="margin-bottom:4px;" data-i18n="all_stock_normal">All Stock Levels Normal</h3>
                            <p style="color:var(--text-secondary); font-size:13px; margin:0;" data-i18n="all_stock_normal_desc">All chemicals and consumables are above minimum alert thresholds.</p>
                        </div>
                    `;
                }

                container.innerHTML = `
                    ${approvalRequestsHTML}
                    ${operatingTasksHTML}
                    ${waitingTasksHTML}
                    ${stockAlertsHTML}
                `;
            } else if (role === 'worker') {
                container.innerHTML = `
                    <div class="glass-panel">
                        <h2><bdi>${this.escapeHTML(this.state.currentUser.name)}</bdi> — <span data-i18n="nav_tasks">Sanitation Tasks</span></h2>
                        <p style="color: var(--text-secondary); margin-top:8px;" data-i18n="worker_dashboard_desc">Check your assigned sanitation schedule, record washdown evidence, and log material consumption.</p>
                        <button class="btn btn-primary mt-24" onclick="App.switchView('tasks')" data-i18n="nav_tasks">Go to Tasks</button>
                    </div>
                `;
            } else if (role === 'validator') {
                container.innerHTML = `
                    <div class="glass-panel">
                        <h2 data-i18n="validator">Maintenance Representative</h2>
                        <p style="color: var(--text-secondary); margin-top:8px;" data-i18n="validator_dashboard_desc">Review completed sanitation runs, inspect before and after photos, and record approval or rejection.</p>
                        <button class="btn btn-primary mt-24" onclick="App.switchView('tasks')" data-i18n="nav_tasks">Go to Tasks</button>
                    </div>
                `;
            }
        } catch (err) {
            container.innerHTML = `<div class="glass-panel text-danger">${this.escapeHTML(i18n.t('error_loading_dashboard'))}: ${this.escapeHTML(err.message)}</div>`;
        }
        i18n.translateDOM();
    },

    async approveSupervisorAccess(userId, approve) {
        try {
            await API.approveUser(userId, approve);
            this.showToast(approve ? i18n.t('toast_supervisor_approved') : i18n.t('toast_registration_rejected'));
            this.renderDashboardView();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    renderBarChart(elementId, dataset) {
        const container = document.getElementById(elementId);
        if (!container) return;

        if (!dataset || dataset.length === 0) {
            container.innerHTML = `<div style="width: 100%; display: flex; align-items: center; justify-content: center; color: var(--text-muted); font-size: 13px; min-height: 150px;" data-i18n="no_data">No data available</div>`;
            if (window.i18n) window.i18n.translateDOM();
            return;
        }

        const maxValue = Math.max(...dataset.map(d => d.value), 1);

        const gridlinesHTML = [0.25, 0.5, 0.75].map(ratio => {
            const heightPercent = ratio * 85;
            const gridValue = (ratio * maxValue).toFixed(1).replace(/\.0$/, '');
            return `
                <div style="position: absolute; inset-inline: 0; bottom: ${heightPercent}%; border-top: 1px dashed var(--border-color); pointer-events: none; z-index: 1;">
                    <span class="mono-num" style="position: absolute; inset-inline-start: 6px; bottom: 2px; font-size: 10px; color: var(--text-muted);">${gridValue}</span>
                </div>
            `;
        }).join('');

        const barsHTML = dataset.map(d => {
            const heightPercent = (d.value / maxValue) * 85;
            const isPeak = d.value === maxValue && maxValue > 0;
            let suffix = '';
            if (elementId.includes('perf') && !elementId.includes('supervisor')) {
                suffix = ` ${i18n.t('min_label')}`;
            } else if (elementId.includes('machine')) {
                suffix = ` ${i18n.t('min_label')}`;
            }
            const displayValue = `${d.value}${suffix}`;

            return `
                <div class="chart-bar-wrapper" style="z-index: 2;">
                    <div class="chart-bar ${isPeak ? 'is-peak' : ''}" style="height: ${heightPercent}%;" data-value="${this.escapeHTML(displayValue)}"></div>
                    <div class="chart-label" title="${this.escapeHTML(d.label)}">${this.escapeHTML(d.label)}</div>
                </div>
            `;
        }).join('');

        container.innerHTML = gridlinesHTML + barsHTML;
    },

    renderRankedList(elementId, dataset, unitSuffix = '') {
        const container = document.getElementById(elementId);
        if (!container) return;

        if (!dataset || dataset.length === 0) {
            container.innerHTML = `<div style="color: var(--text-muted); font-size: 13px; padding: 24px 0; text-align: center;" data-i18n="no_data">No data available</div>`;
            if (window.i18n) window.i18n.translateDOM();
            return;
        }

        const sorted = [...dataset].sort((a, b) => b.value - a.value);
        const maxVal = Math.max(...sorted.map(d => d.value), 1);

        container.innerHTML = `<div class="ranked-list">${sorted.map((d, idx) => {
            const pct = Math.max(4, Math.round((d.value / maxVal) * 100));
            return `
                <div class="ranked-row">
                    <div class="ranked-row-head">
                        <span class="ranked-row-name"><bdi>${this.escapeHTML(d.label)}</bdi></span>
                        <span class="ranked-row-val">${this.escapeHTML(d.value)}${unitSuffix ? ' ' + this.escapeHTML(unitSuffix) : ''}</span>
                    </div>
                    <div class="ranked-bar-track">
                        <div class="ranked-bar-fill ${idx === 0 ? '' : 'muted'}" style="width: ${pct}%;"></div>
                    </div>
                </div>
            `;
        }).join('')}</div>`;
    },

    // --- 2. Users View (Coordinator Only) ---
    async renderUsersView() {
        const container = document.getElementById('view-content');
        container.innerHTML = `
            <div class="glass-panel">
                <!-- Header row with title and + button -->
                <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:16px;">
                    <h3 data-i18n="nav_users">Active User Accounts</h3>
                    <button
                        id="toggle-add-user-btn"
                        onclick="App.toggleAddUserPanel()"
                        class="btn btn-primary"
                        style="width:36px; height:36px; padding:0; font-size:22px; line-height:1; border-radius:50%; display:flex; align-items:center; justify-content:center; flex-shrink:0;"
                        title="Add New User"
                    >+</button>
                </div>

                <!-- Collapsible Add User Form -->
                <div id="add-user-panel" style="display:none; margin-bottom:24px; padding:20px; background:var(--bg-raised); border-radius:12px; border:1px solid var(--border-color);">
                    <h4 data-i18n="btn_add" style="margin-bottom:16px;">Create User Account</h4>
                    <form onsubmit="App.handleCreateUser(event)">
                        <div class="form-group">
                            <label data-i18n="name_label">Full Name</label>
                            <input type="text" id="user-name" class="form-control" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="username">Username</label>
                            <input type="text" id="user-username" class="form-control" dir="ltr" required>
                        </div>
                        <div class="form-grid-2">
                            <div class="form-group">
                                <label data-i18n="phone_label">WhatsApp Phone</label>
                                <input type="tel" id="user-phone" class="form-control" dir="ltr" placeholder="+212600000000" required>
                            </div>
                            <div class="form-group">
                                <label data-i18n="email_label">Recovery Email (Gmail)</label>
                                <input type="email" id="user-email" class="form-control" dir="ltr" placeholder="name@gmail.com" required>
                            </div>
                        </div>
                        <div class="form-group">
                            <label data-i18n="password">Password</label>
                            <input type="password" id="user-password" class="form-control" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="type">User Role</label>
                            <select id="user-role" class="form-control" required onchange="App.applyRoleDefaultPermissions('create-user', this.value)">
                                <option value="coordinator" data-i18n="coordinator">Sanitation Coordinator</option>
                                <option value="supervisor" data-i18n="supervisor">Sanitation Supervisor</option>
                                <option value="worker" data-i18n="worker">Sanitation Worker</option>
                                <option value="validator" data-i18n="validator">Maintenance Representative</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <div class="flex-between" style="margin-bottom:6px;">
                                <label data-i18n="screen_permissions_label" style="margin:0;">Allowed Screens (Custom Access)</label>
                                <button type="button" class="btn btn-secondary btn-sm" style="padding:2px 8px; font-size:11px;" onclick="App.applyRoleDefaultPermissions('create-user', document.getElementById('user-role').value)" data-i18n="btn_reset_role_defaults">Reset to Role Defaults</button>
                            </div>
                            <div id="user-perms-grid" style="display:grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap:6px;">
                                ${this.renderPermissionsCheckboxes('create-user', this.DEFAULT_ROLE_PERMISSIONS.coordinator)}
                            </div>
                        </div>

                        <div style="display:flex; gap:12px;">
                            <button type="submit" class="btn btn-primary" style="flex:1;" data-i18n="btn_add">Add User</button>
                            <button type="button" class="btn btn-secondary" style="flex:0 0 auto;" onclick="App.toggleAddUserPanel()" data-i18n="btn_cancel">Cancel</button>
                        </div>
                    </form>
                </div>

                <!-- Users Table -->
                <div class="table-container">
                    <table id="users-table">
                        <thead>
                            <tr>
                                <th data-i18n="name_label">Name</th>
                                <th data-i18n="type">Role</th>
                                <th data-i18n="status">Status</th>
                                <th data-i18n="action">Action</th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr><td colspan="4" data-i18n="loading">Loading...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>

            <!-- Edit User Modal -->
            <div class="modal-backdrop" id="edit-user-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="edit_user_title">Edit User Account</h3>
                        <button class="modal-close" onclick="document.getElementById('edit-user-modal').style.display='none'">&times;</button>
                    </div>
                    <form onsubmit="App.handleUpdateUser(event)">
                        <input type="hidden" id="edit-user-id">
                        <div class="form-group">
                            <label data-i18n="name_label">Name</label>
                            <input type="text" id="edit-user-name" class="form-control" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="username">Username</label>
                            <input type="text" id="edit-user-username" class="form-control" dir="ltr" required>
                        </div>
                        <div class="form-grid-2">
                            <div class="form-group">
                                <label data-i18n="phone_label">WhatsApp Phone</label>
                                <input type="tel" id="edit-user-phone" class="form-control" dir="ltr" placeholder="+212600000000" required>
                            </div>
                            <div class="form-group">
                                <label data-i18n="email_label">Recovery Email (Gmail)</label>
                                <input type="email" id="edit-user-email" class="form-control" dir="ltr" placeholder="name@gmail.com" required>
                            </div>
                        </div>
                        <div class="form-group">
                            <label data-i18n="new_password_optional_label">New Password (leave blank to keep current)</label>
                            <input type="password" id="edit-user-password" class="form-control" data-i18n-placeholder="new_password_placeholder" placeholder="New password">
                        </div>
                        <div class="form-group">
                            <label data-i18n="type">User Role</label>
                            <select id="edit-user-role" class="form-control" required onchange="App.applyRoleDefaultPermissions('edit-user', this.value)">
                                <option value="coordinator" data-i18n="coordinator">Sanitation Coordinator</option>
                                <option value="supervisor" data-i18n="supervisor">Sanitation Supervisor</option>
                                <option value="worker" data-i18n="worker">Sanitation Worker</option>
                                <option value="validator" data-i18n="validator">Maintenance Representative</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <div class="flex-between" style="margin-bottom:6px;">
                                <label data-i18n="screen_permissions_label" style="margin:0;">Allowed Screens (Custom Access)</label>
                                <button type="button" class="btn btn-secondary btn-sm" style="padding:2px 8px; font-size:11px;" onclick="App.applyRoleDefaultPermissions('edit-user', document.getElementById('edit-user-role').value)" data-i18n="btn_reset_role_defaults">Reset to Role Defaults</button>
                            </div>
                            <div id="edit-user-perms-grid" style="display:grid; grid-template-columns: repeat(auto-fit, minmax(170px, 1fr)); gap:6px;"></div>
                        </div>

                        <div class="form-group">
                            <label data-i18n="profile_image">Profile Picture</label>
                            <div style="display:flex; gap:16px; align-items:center;">
                                <div id="edit-user-avatar-container"></div>
                                <div class="photo-uploader-box" style="flex:1; min-height:80px; padding:12px;" onclick="document.getElementById('edit-user-file').click()">
                                    <span style="font-size:12px;" data-i18n="change_profile_img">Change Photo</span>
                                </div>
                                <input type="file" id="edit-user-file" style="display:none;" accept="image/*" onchange="App.handleUserPhotoUpload(this, 'edit-user-avatar-container', 'edit-user-photo-data')">
                                <input type="hidden" id="edit-user-photo-data">
                            </div>
                        </div>
                        <button type="submit" class="btn btn-primary" style="width:100%;" data-i18n="btn_save">Save Changes</button>
                    </form>
                </div>
            </div>
        `;

        try {
            const users = await API.getUsers();
            this.state.users = users;
            const tbody = document.querySelector('#users-table tbody');
            tbody.innerHTML = users.map(u => `
                <tr>
                    <td>
                        <div class="flex-gap-12">
                            ${this.renderAvatar(u, 'avatar-sm')}
                            <div style="display:flex; flex-direction:column;">
                                <div style="font-weight:500;"><bdi>${this.escapeHTML(u.name)}</bdi></div>
                                <div style="font-size:12px; color:var(--text-secondary);">
                                    <bdi dir="ltr">@${this.escapeHTML(u.username)}</bdi>
                                    ${u.phone ? ` · <span class="mono-num"><bdi dir="ltr">${this.escapeHTML(u.phone)}</bdi></span>` : ` · <span style="color:var(--warning);">${this.escapeHTML(i18n.t('no_phone'))}</span>`}
                                    ${u.email ? ` · <bdi dir="ltr">${this.escapeHTML(u.email)}</bdi>` : ` · <span style="color:var(--warning);">${this.escapeHTML(i18n.t('no_email'))}</span>`}
                                </div>
                            </div>
                        </div>
                    </td>
                    <td data-label="${this.escapeHTML(i18n.t('type'))}"><span class="user-role-${this.escapeHTML(u.role)}">${this.escapeHTML(i18n.t(u.role))}</span></td>
                    <td data-label="${this.escapeHTML(i18n.t('status'))}"><span class="status-badge badge-${u.is_active ? 'active' : 'inactive'}">${this.escapeHTML(u.is_active ? i18n.t('active') : i18n.t('inactive'))}</span></td>
                    <td data-label="${this.escapeHTML(i18n.t('action'))}">
                        <div style="display:flex; gap:8px; flex-wrap:wrap;">
                            <button class="btn btn-secondary" style="padding:6px 12px; font-size:12px;" onclick="App.openEditUserModal(${u.id})" data-i18n="btn_edit">Edit</button>
                            ${u.is_active && u.username !== 'admin' ? `
                                <button class="btn btn-danger" style="padding:6px 12px; font-size:12px;" onclick="App.deactivateUserAccount(${u.id})" data-i18n="btn_delete">Deactivate</button>
                            ` : ''}
                            ${u.is_active ? `
                                <button class="btn btn-secondary" style="padding:6px 12px; font-size:12px;" onclick="App.generateResetCode(${u.id})" data-i18n="btn_generate_reset">Reset Code</button>
                            ` : ''}
                        </div>
                    </td>
                </tr>
            `).join('');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
        i18n.translateDOM();
    },

    toggleAddUserPanel() {
        const panel = document.getElementById('add-user-panel');
        const btn = document.getElementById('toggle-add-user-btn');
        if (!panel) return;
        const isOpen = panel.style.display !== 'none';
        panel.style.display = isOpen ? 'none' : 'block';
        if (btn) btn.textContent = isOpen ? '+' : '×';
        // Auto-focus first input when opening
        if (!isOpen) {
            setTimeout(() => {
                const firstInput = panel.querySelector('input');
                if (firstInput) firstInput.focus();
            }, 50);
        }
    },

    toggleAddFacilityPanel() {
        const panel = document.getElementById('add-facility-panel');
        const btn = document.getElementById('toggle-add-facility-btn');
        if (!panel) return;
        const isOpen = panel.style.display !== 'none';
        panel.style.display = isOpen ? 'none' : 'block';
        if (btn) btn.textContent = isOpen ? '+' : '×';
        if (!isOpen) {
            setTimeout(() => {
                const firstInput = panel.querySelector('input, select');
                if (firstInput) firstInput.focus();
            }, 50);
        }
    },

    toggleAddProtocolPanel() {
        const panel = document.getElementById('add-protocol-panel');
        const btn = document.getElementById('toggle-add-protocol-btn');
        if (!panel) return;
        const isOpen = panel.style.display !== 'none';
        panel.style.display = isOpen ? 'none' : 'block';
        if (btn) btn.textContent = isOpen ? '+' : '×';
        if (!isOpen) {
            setTimeout(() => {
                const firstInput = panel.querySelector('input, select');
                if (firstInput) firstInput.focus();
            }, 50);
        }
    },

    toggleAddInventoryPanel() {
        const panel = document.getElementById('add-inventory-panel');
        const btn = document.getElementById('toggle-add-inventory-btn');
        if (!panel) return;
        const isOpen = panel.style.display !== 'none';
        panel.style.display = isOpen ? 'none' : 'block';
        if (btn) btn.textContent = isOpen ? '+' : '×';
        if (!isOpen) {
            setTimeout(() => {
                const firstInput = panel.querySelector('input, select');
                if (firstInput) firstInput.focus();
            }, 50);
        }
    },

    toggleAddTaskPanel() {
        const panel = document.getElementById('add-task-panel');
        const btn = document.getElementById('toggle-add-task-btn');
        if (!panel) return;
        const isOpen = panel.style.display !== 'none';
        panel.style.display = isOpen ? 'none' : 'block';
        if (btn) btn.textContent = isOpen ? '+' : '×';
        if (!isOpen) {
            setTimeout(() => {
                const firstInput = panel.querySelector('input, select');
                if (firstInput) firstInput.focus();
            }, 50);
        }
    },

    getNodePath(nodeId, nodes) {
        const path = [];
        if (!nodeId) return path;
        let current = nodes.find(n => n.id === parseInt(nodeId));
        while (current) {
            path.unshift(current.id);
            if (current.parent_id === null) break;
            current = nodes.find(n => n.id === current.parent_id);
        }
        return path;
    },

    renderFacilityCascade(containerId, targetInputId, selectedNodeId = null) {
        const container = typeof containerId === 'string' ? document.getElementById(containerId) : containerId;
        const targetInput = document.getElementById(targetInputId);
        if (!container || !targetInput) return;

        const nodes = this.state.facilityNodes || [];
        const path = this.getNodePath(selectedNodeId, nodes);

        container.innerHTML = '';
        
        let currentParentId = null;
        let depth = 0;
        
        const getLabelForNodes = (lvlNodes) => {
            if (lvlNodes.length === 0) return i18n.t('select_machine');
            const types = [...new Set(lvlNodes.map(n => n.type))];
            if (types.length === 1) {
                const t = types[0];
                return i18n.t(t) || t;
            }
            return i18n.t('select_machine') || 'Component';
        };

        while (true) {
            const levelChildren = nodes.filter(n => n.parent_id === currentParentId);
            if (levelChildren.length === 0) break;

            const group = document.createElement('div');
            group.className = 'form-group mb-12';

            const rawLabel = getLabelForNodes(levelChildren);
            const labelText = rawLabel.charAt(0).toUpperCase() + rawLabel.slice(1);

            const label = document.createElement('label');
            label.textContent = labelText;
            group.appendChild(label);

            const select = document.createElement('select');
            select.className = 'form-control';
            select.dataset.depth = depth;

            const defaultOpt = document.createElement('option');
            defaultOpt.value = '';
            defaultOpt.textContent = `-- ${i18n.t('select_prefix')} ${labelText} --`;
            select.appendChild(defaultOpt);

            levelChildren.forEach(child => {
                const opt = document.createElement('option');
                opt.value = child.id;
                opt.textContent = child.name;
                select.appendChild(opt);
            });

            group.appendChild(select);
            container.appendChild(group);

            const pathVal = path[depth];
            if (pathVal !== undefined && levelChildren.some(c => c.id === pathVal)) {
                select.value = pathVal;
                currentParentId = pathVal;
                depth++;
            } else {
                break;
            }
        }

        const selects = container.querySelectorAll('select');
        selects.forEach((select, idx) => {
            select.addEventListener('change', () => {
                const newPath = [];
                for (let i = 0; i <= idx; i++) {
                    const val = selects[i].value;
                    if (val) newPath.push(parseInt(val));
                }
                const finalSelectedId = newPath.length > 0 ? newPath[newPath.length - 1] : null;
                this.renderFacilityCascade(containerId, targetInputId, finalSelectedId);
            });
        });

        let lastSelectedId = '';
        for (let i = selects.length - 1; i >= 0; i--) {
            if (selects[i].value) {
                lastSelectedId = selects[i].value;
                break;
            }
        }
        targetInput.value = lastSelectedId;
        targetInput.dispatchEvent(new Event('change'));
    },

    async handleCreateUser(e) {
        e.preventDefault();
        const name = document.getElementById('user-name').value;
        const username = document.getElementById('user-username').value;
        const phone = document.getElementById('user-phone').value.trim();
        const email = document.getElementById('user-email').value.trim();
        const password = document.getElementById('user-password').value;
        const role = document.getElementById('user-role').value;
        const permissions = this.readPermissionsCheckboxes('create-user');

        try {
            await API.createUser({ name, username, phone, email, password, role, permissions });
            this.showToast(i18n.t('toast_user_created'));
            this.renderUsersView();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    openEditUserModal(userId) {
        const user = this.state.users.find(u => u.id === userId);
        if (!user) return;

        document.getElementById('edit-user-id').value = user.id;
        document.getElementById('edit-user-name').value = user.name;
        document.getElementById('edit-user-username').value = user.username;
        document.getElementById('edit-user-phone').value = user.phone || '';
        const editEmailEl = document.getElementById('edit-user-email');
        if (editEmailEl) editEmailEl.value = user.email || '';
        document.getElementById('edit-user-password').value = '';
        document.getElementById('edit-user-role').value = user.role;

        const permsGrid = document.getElementById('edit-user-perms-grid');
        if (permsGrid) {
            const effective = Array.isArray(user.permissions)
                ? user.permissions
                : (this.DEFAULT_ROLE_PERMISSIONS[user.role] || ['tasks']);
            permsGrid.innerHTML = this.renderPermissionsCheckboxes('edit-user', effective);
        }

        document.getElementById('edit-user-photo-data').value = '';
        const editFile = document.getElementById('edit-user-file');
        if (editFile) editFile.value = '';
        document.getElementById('edit-user-avatar-container').innerHTML = this.renderAvatar(user, 'avatar-lg');

        document.getElementById('edit-user-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    async handleUpdateUser(e) {
        e.preventDefault();
        const id = document.getElementById('edit-user-id').value;
        const name = document.getElementById('edit-user-name').value;
        const username = document.getElementById('edit-user-username').value.trim();
        const phone = document.getElementById('edit-user-phone').value.trim();
        const email = document.getElementById('edit-user-email')?.value.trim() || '';
        const password = document.getElementById('edit-user-password').value;
        const role = document.getElementById('edit-user-role').value;
        const permissions = this.readPermissionsCheckboxes('edit-user');
        const profile_image = document.getElementById('edit-user-photo-data').value;

        if (!username) {
            this.showToast(i18n.t('username_empty_error'), "error");
            return;
        }

        const payload = { name, username, phone, email, role, permissions };
        if (password) {
            payload.password = password;
        }
        if (profile_image) {
            payload.profile_image = profile_image;
        }

        try {
            const res = await API.updateUser(id, payload);
            if (this.state.currentUser && parseInt(id, 10) === this.state.currentUser.id) {
                const updated = (res && res.user) ? res.user : { ...this.state.currentUser, name, username, phone, email, role, permissions };
                this.state.currentUser = { ...this.state.currentUser, ...updated };
                localStorage.setItem('sms_user', JSON.stringify(this.state.currentUser));
                this.refreshSidebarUserInfo();
                this.refreshSidebarMenu();
            }
            this.showToast(i18n.t('toast_user_updated'));
            document.getElementById('edit-user-modal').style.display = 'none';
            this.renderUsersView();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async deactivateUserAccount(userId) {
        if (!confirm(i18n.t('confirm_deactivate_user'))) return;
        try {
            await API.deleteUser(userId);
            this.showToast(i18n.t('toast_user_deactivated'));
            this.renderUsersView();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async generateResetCode(userId) {
        try {
            const res = await API.generateResetCode(userId);

            let modal = document.getElementById('reset-code-popup-modal');
            if (!modal) {
                modal = document.createElement('div');
                modal.id = 'reset-code-popup-modal';
                modal.className = 'modal-backdrop';
                document.body.appendChild(modal);
            }

            modal.innerHTML = `
                <div class="glass-panel modal-content" style="max-width: 400px; text-align: center; padding: 24px;">
                    <h3 data-i18n="reset_code_popup_title">Reset Code Generated</h3>
                    <p style="margin-top: 16px; color: var(--text-secondary);" data-i18n="reset_code_popup_body">
                        Please share this recovery reset code with the user (expires in 24 hours):
                    </p>
                    <div class="mono-num" dir="ltr" style="font-size: 36px; font-weight: bold; letter-spacing: 4px; color: var(--primary); margin: 24px 0; background: var(--bg-raised); padding: 12px; border-radius: 8px; border: 1px dashed var(--primary);">
                        ${this.escapeHTML(res.reset_code)}
                    </div>
                    <button class="btn btn-primary" style="width: 100%;" onclick="document.getElementById('reset-code-popup-modal').style.display='none'" data-i18n="ok_label">OK</button>
                </div>
            `;
            modal.style.display = 'flex';
            i18n.translateDOM();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async generateResetCodeFromRequest(userId) {
        await this.generateResetCode(userId);
        this.renderDashboardView();
    },

    // --- 3. Facility Hierarchy View ---
    async renderFacilityView() {
        const container = document.getElementById('view-content');
        const role = this.state.currentUser.role;

        let formHTML = '';
        let toggleButtonHTML = '';
        if (role === 'coordinator') {
            toggleButtonHTML = `
                <button
                    id="toggle-add-facility-btn"
                    onclick="App.toggleAddFacilityPanel()"
                    class="btn btn-primary"
                    style="width:36px; height:36px; padding:0; font-size:22px; line-height:1; border-radius:50%; display:flex; align-items:center; justify-content:center; flex-shrink:0;"
                    title="Add Facility Element"
                >+</button>
            `;
            formHTML = `
                <!-- Collapsible Add Facility Form -->
                <div id="add-facility-panel" style="display:none; margin-bottom:24px; padding:20px; background:var(--bg-raised); border-radius:12px; border:1px solid var(--border-color);">
                    <h4 data-i18n="btn_add" style="margin-bottom:16px;">Add Facility Element</h4>
                    <form onsubmit="App.handleCreateFacilityNode(event)">
                        <div class="form-group">
                            <label data-i18n="name_label">Name</label>
                            <input type="text" id="node-name" class="form-control" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="node_type">Type</label>
                            <select id="node-type" class="form-control" required onchange="App.handleNodeTypeChange(this.value)">
                                <option value="facility" data-i18n="facility">Facility</option>
                                <option value="station" data-i18n="station">Station</option>
                                <option value="area" data-i18n="area">Area</option>
                                <option value="machine" data-i18n="machine">Machine</option>
                                <option value="line" data-i18n="production_line">Production Line</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="parent_node">Parent Node</label>
                            <select id="node-parent" class="form-control">
                                <option value="" data-i18n="select_parent">Select Parent (Optional for Facility)</option>
                            </select>
                        </div>
                        <div class="form-group" id="node-assigned-protocol-group" style="display:none;">
                            <label data-i18n="assigned_protocol">Default Sanitation Protocol</label>
                            <select id="node-protocol" class="form-control">
                                <option value="" data-i18n="no_protocol">None</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="description">Description</label>
                            <textarea id="node-desc" class="form-control" rows="2"></textarea>
                        </div>
                        <div style="display:flex; gap:12px;">
                            <button type="submit" class="btn btn-primary" style="flex:1;" data-i18n="btn_add">Create Node</button>
                            <button type="button" class="btn btn-secondary" style="flex:0 0 auto;" onclick="App.toggleAddFacilityPanel()" data-i18n="btn_cancel">Cancel</button>
                        </div>
                    </form>
                </div>
            `;
        }

        const canEditFacility = role === 'coordinator';
        container.innerHTML = `
            <div class="glass-panel">
                <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:16px;">
                    <h3 data-i18n="facility_builder">Facility Structure</h3>
                    ${toggleButtonHTML}
                </div>
                
                ${formHTML}
                
                <div id="facility-tree-container" class="mt-24">
                    <span data-i18n="loading">Loading...</span>
                </div>
            </div>
            
            <!-- Update Node Modal -->
            <div class="modal-backdrop" id="edit-node-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="${canEditFacility ? 'edit_facility_title' : 'view_facility_title'}">${canEditFacility ? 'Edit Facility Component' : 'Facility Component Details'}</h3>
                        <button class="modal-close" onclick="document.getElementById('edit-node-modal').style.display='none'">&times;</button>
                    </div>
                    <form onsubmit="App.handleUpdateFacilityNode(event)">
                        <input type="hidden" id="edit-node-id">
                        <div class="form-group">
                            <label data-i18n="name_label">Name</label>
                            <input type="text" id="edit-node-name" class="form-control" required ${canEditFacility ? '' : 'disabled'}>
                        </div>
                        <div class="form-group">
                            <label data-i18n="status">Status</label>
                            <select id="edit-node-status" class="form-control" ${canEditFacility ? '' : 'disabled'}>
                                <option value="active" data-i18n="active">Active</option>
                                <option value="inactive" data-i18n="inactive">Inactive</option>
                                <option value="maintenance" data-i18n="maintenance">Maintenance</option>
                            </select>
                        </div>
                        <div class="form-group" id="edit-node-protocol-group">
                            <label data-i18n="assigned_protocol">Assigned Protocol</label>
                            <select id="edit-node-protocol" class="form-control" ${canEditFacility ? '' : 'disabled'}>
                                <option value="" data-i18n="no_protocol">None</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="description">Description</label>
                            <textarea id="edit-node-desc" class="form-control" rows="2" ${canEditFacility ? '' : 'disabled'}></textarea>
                        </div>
                        <div class="flex-between">
                            ${canEditFacility ? `
                                <button type="submit" class="btn btn-primary" data-i18n="btn_save">Save Changes</button>
                                <button type="button" class="btn btn-danger" onclick="App.deleteFacilityNode()" data-i18n="btn_delete">Delete Node</button>
                            ` : `
                                <button type="button" class="btn btn-secondary" style="width:100%;" onclick="document.getElementById('edit-node-modal').style.display='none'" data-i18n="btn_close">Close</button>
                            `}
                        </div>
                    </form>
                </div>
            </div>
        `;

        await this.loadFacilityDataAndRender();
        i18n.translateDOM();
    },

    handleNodeTypeChange(val) {
        const group = document.getElementById('node-assigned-protocol-group');
        // Protocols can be assigned directly to Machines and Production Lines
        if (val === 'machine' || val === 'line' || val === 'production_line') {
            group.style.display = 'block';
        } else {
            group.style.display = 'none';
        }
    },

    async loadFacilityDataAndRender() {
        try {
            const nodes = await API.getFacilityHierarchy();
            const protocols = await API.getProtocols();
            this.state.facilityNodes = nodes;
            this.state.protocols = protocols;

            // Populate parent selects
            const parentSelect = document.getElementById('node-parent');
            if (parentSelect) {
                parentSelect.innerHTML = `<option value="" data-i18n="select_parent">${this.escapeHTML(i18n.t('select_parent'))}</option>` +
                    nodes.map(n => `<option value="${n.id}">${this.escapeHTML(n.name)} (${this.escapeHTML(i18n.t(n.type))})</option>`).join('');
            }

            const protoSelect = document.getElementById('node-protocol');
            if (protoSelect) {
                protoSelect.innerHTML = `<option value="" data-i18n="no_protocol">${this.escapeHTML(i18n.t('no_protocol'))}</option>` +
                    protocols.map(p => `<option value="${p.id}">${this.escapeHTML(this.getLocalizedProtocol(p).name)}</option>`).join('');
            }

            const editProtoSelect = document.getElementById('edit-node-protocol');
            if (editProtoSelect) {
                editProtoSelect.innerHTML = `<option value="" data-i18n="no_protocol">${this.escapeHTML(i18n.t('no_protocol'))}</option>` +
                    protocols.map(p => `<option value="${p.id}">${this.escapeHTML(this.getLocalizedProtocol(p).name)}</option>`).join('');
            }

            // Build tree
            const container = document.getElementById('facility-tree-container');
            container.innerHTML = this.buildHTMLTree(nodes, null);
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    buildHTMLTree(nodes, parentId) {
        const children = nodes.filter(n => n.parent_id === parentId);
        if (children.length === 0) return '';

        return `
            <ul class="hierarchy-tree">
                ${children.map(c => `
                    <li class="tree-node">
                        <div class="node-item" onclick="App.openEditNodeModal(${c.id})">
                            <span class="node-type-badge type-${this.escapeHTML(c.type)}">${this.escapeHTML(i18n.t(c.type))}</span>
                            <span style="font-weight:500;"><bdi>${this.escapeHTML(c.name)}</bdi></span>
                            <span class="status-badge badge-${this.escapeHTML(c.status)}">${this.escapeHTML(i18n.t(c.status))}</span>
                        </div>
                        ${this.buildHTMLTree(nodes, c.id)}
                    </li>
                `).join('')}
            </ul>
        `;
    },

    openEditNodeModal(nodeId) {
        const node = this.state.facilityNodes.find(n => n.id === nodeId);
        if (!node) return;

        document.getElementById('edit-node-id').value = node.id;
        document.getElementById('edit-node-name').value = node.name;
        document.getElementById('edit-node-status').value = node.status;
        document.getElementById('edit-node-desc').value = node.description || '';

        const protoSelectGroup = document.getElementById('edit-node-protocol-group');
        if (node.type === 'machine' || node.type === 'line' || node.type === 'production_line') {
            protoSelectGroup.style.display = 'block';
            document.getElementById('edit-node-protocol').value = node.assigned_protocol_id || '';
        } else {
            protoSelectGroup.style.display = 'none';
        }

        document.getElementById('edit-node-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    async handleCreateFacilityNode(e) {
        e.preventDefault();
        const name = document.getElementById('node-name').value;
        const type = document.getElementById('node-type').value;
        const parent_id = document.getElementById('node-parent').value;
        const assigned_protocol_id = document.getElementById('node-protocol').value;
        const description = document.getElementById('node-desc').value;

        try {
            await API.createFacilityNode({ name, type, parent_id, assigned_protocol_id, description });
            this.showToast(i18n.t('add_node_success'));
            document.getElementById('node-name').value = '';
            document.getElementById('node-desc').value = '';
            this.toggleAddFacilityPanel();
            this.loadFacilityDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleUpdateFacilityNode(e) {
        e.preventDefault();
        const id = document.getElementById('edit-node-id').value;
        const name = document.getElementById('edit-node-name').value;
        const status = document.getElementById('edit-node-status').value;
        const assigned_protocol_id = document.getElementById('edit-node-protocol').value;
        const description = document.getElementById('edit-node-desc').value;

        try {
            await API.updateFacilityNode(id, { name, status, assigned_protocol_id, description });
            this.showToast(i18n.t('toast_node_updated'));
            document.getElementById('edit-node-modal').style.display = 'none';
            this.loadFacilityDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async deleteFacilityNode() {
        const id = document.getElementById('edit-node-id').value;
        if (!confirm(i18n.t('delete_node_confirm'))) return;

        try {
            await API.deleteFacilityNode(id);
            this.showToast(i18n.t('toast_node_deleted'));
            document.getElementById('edit-node-modal').style.display = 'none';
            this.loadFacilityDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    // --- 4. Sanitation Protocols View ---
    async renderProtocolsView() {
        const container = document.getElementById('view-content');
        const role = this.state.currentUser.role;
        const canWriteProtocols = role === 'coordinator' || role === 'supervisor';
        container.innerHTML = `
            <div class="glass-panel">
                <div style="display:flex; align-items:center; justify-content:space-between; margin-bottom:16px;">
                    <h3 data-i18n="protocol_title">Available Protocols</h3>
                    ${canWriteProtocols ? `
                    <button
                        id="toggle-add-protocol-btn"
                        onclick="App.toggleAddProtocolPanel()"
                        class="btn btn-primary"
                        style="width:36px; height:36px; padding:0; font-size:22px; line-height:1; border-radius:50%; display:flex; align-items:center; justify-content:center; flex-shrink:0;"
                        title="Add New Protocol"
                    >+</button>
                    ` : ''}
                </div>

                ${canWriteProtocols ? `
                <!-- Collapsible Add Protocol Form -->
                <div id="add-protocol-panel" style="display:none; margin-bottom:24px; padding:20px; background:var(--bg-raised); border-radius:12px; border:1px solid var(--border-color);">
                    <h4 id="protocol-form-title" data-i18n="btn_add" style="margin-bottom:16px;">Create Protocol Template</h4>
                    <form onsubmit="App.handleCreateProtocol(event)" id="protocol-form">
                        <input type="hidden" id="proto-id">

                        <!-- Duration (shared across all languages) -->
                        <div class="form-group">
                            <label data-i18n="estimated_duration">Estimated Duration (minutes)</label>
                            <input type="number" id="proto-duration" class="form-control" required min="1">
                        </div>

                        <!-- Language tabs -->
                        <div style="margin-bottom:16px;">
                            <div style="display:flex; gap:4px; border-bottom:2px solid var(--border-color); margin-bottom:16px;">
                                <button type="button" class="proto-lang-tab proto-lang-tab-active" data-tab="fr"
                                    onclick="App.switchProtoTab('fr')"
                                    style="padding:8px 16px; background:none; border:none; color:var(--primary); font-weight:700; font-size:14px; cursor:pointer; border-bottom:2px solid var(--primary); margin-bottom:-2px;">FR — Français</button>
                                <button type="button" class="proto-lang-tab" data-tab="en"
                                    onclick="App.switchProtoTab('en')"
                                    style="padding:8px 16px; background:none; border:none; color:var(--text-secondary); font-weight:600; font-size:14px; cursor:pointer;">EN — English</button>
                                <button type="button" class="proto-lang-tab" data-tab="ar"
                                    onclick="App.switchProtoTab('ar')"
                                    style="padding:8px 16px; background:none; border:none; color:var(--text-secondary); font-weight:600; font-size:14px; cursor:pointer;">AR — العربية</button>
                            </div>

                            <!-- FR Tab -->
                            <div id="proto-tab-fr">
                                <div class="form-group">
                                    <label>Nom du protocole (FR)</label>
                                    <input type="text" id="proto-name-fr" class="form-control" placeholder="ex: Désinfection quotidienne à l'alcool">
                                </div>
                                <div class="form-group">
                                    <label>Description (Français)</label>
                                    <textarea id="proto-desc-fr" class="form-control" rows="2" placeholder="Description en français..."></textarea>
                                </div>
                                <div class="form-group">
                                    <div class="flex-between">
                                        <label>Étapes d'exécution</label>
                                        <button type="button" class="btn btn-secondary" style="padding:4px 8px; font-size:12px;" onclick="App.addProtocolStepInput('fr')">+ Ajouter étape</button>
                                    </div>
                                    <div id="protocol-steps-fr-container" style="margin-top:8px; display:flex; flex-direction:column; gap:8px;">
                                        <input type="text" class="form-control proto-step-fr-input" placeholder="Étape 1">
                                    </div>
                                </div>
                            </div>

                            <!-- EN Tab (hidden by default) -->
                            <div id="proto-tab-en" style="display:none;">
                                <div class="form-group">
                                    <label>Protocol Name (EN) <span style="color:var(--text-secondary); font-size:12px;">(optional)</span></label>
                                    <input type="text" id="proto-name" class="form-control" placeholder="e.g. Daily Alcohol Sanitization">
                                </div>
                                <div class="form-group">
                                    <label>Description (English)</label>
                                    <textarea id="proto-desc" class="form-control" rows="2" placeholder="English description..."></textarea>
                                </div>
                                <div class="form-group">
                                    <div class="flex-between">
                                        <label>Execution Steps</label>
                                        <button type="button" class="btn btn-secondary" style="padding:4px 8px; font-size:12px;" onclick="App.addProtocolStepInput('en')">+ Add Step</button>
                                    </div>
                                    <div id="protocol-steps-container" style="margin-top:8px; display:flex; flex-direction:column; gap:8px;">
                                        <input type="text" class="form-control proto-step-input" placeholder="Step 1">
                                    </div>
                                </div>
                            </div>

                            <!-- AR Tab (hidden by default, RTL) -->
                            <div id="proto-tab-ar" style="display:none;" dir="rtl">
                                <div class="form-group">
                                    <label>اسم البروتوكول (AR) <span style="color:var(--text-secondary); font-size:12px;">(اختياري)</span></label>
                                    <input type="text" id="proto-name-ar" class="form-control" placeholder="مثال: التعقيم اليومي بالكحول" style="text-align:right;">
                                </div>
                                <div class="form-group">
                                    <label>الوصف (عربي)</label>
                                    <textarea id="proto-desc-ar" class="form-control" rows="2" placeholder="الوصف بالعربية..." style="text-align:right;"></textarea>
                                </div>
                                <div class="form-group">
                                    <div class="flex-between">
                                        <label>خطوات التنفيذ</label>
                                        <button type="button" class="btn btn-secondary" style="padding:4px 8px; font-size:12px;" onclick="App.addProtocolStepInput('ar')">+ إضافة خطوة</button>
                                    </div>
                                    <div id="protocol-steps-ar-container" style="margin-top:8px; display:flex; flex-direction:column; gap:8px;">
                                        <input type="text" class="form-control proto-step-ar-input" placeholder="الخطوة 1" style="text-align:right;">
                                    </div>
                                </div>
                            </div>
                        </div>

                        <!-- Requirements (shared) -->
                        <div class="form-group">
                            <label data-i18n="required_items">Required Consumables/Chemicals</label>
                            <div id="protocol-reqs-container" style="display:flex; flex-direction:column; gap:8px; margin-top:8px;"></div>
                            <button type="button" class="btn btn-secondary mt-12" style="padding:4px 8px; font-size:12px;" onclick="App.addProtocolReqInput()" data-i18n="add_requirement">+ Add Requirement</button>
                        </div>

                        <div style="display:flex; gap:12px;">
                            <button type="submit" class="btn btn-primary" id="proto-submit-btn" style="flex:1;" data-i18n="btn_add">Add Protocol</button>
                            <button type="button" class="btn btn-secondary" id="proto-reset-btn" onclick="App.resetProtocolForm()" style="flex:0 0 auto;" data-i18n="btn_cancel">Cancel</button>
                        </div>
                    </form>
                </div>
                ` : ''}

                <div id="protocols-list-container" style="display:flex; flex-direction:column; gap:16px;">
                    <span data-i18n="loading">Loading...</span>
                </div>
            </div>
        `;

        await this.loadProtocolsDataAndRender();
        this.switchProtoTab(['fr', 'en', 'ar'].includes(i18n.currentLang) ? i18n.currentLang : 'en');
        i18n.translateDOM();
    },

    switchProtoTab(lang) {
        ['fr', 'en', 'ar'].forEach(l => {
            const tab = document.getElementById(`proto-tab-${l}`);
            const btn = document.querySelector(`.proto-lang-tab[data-tab="${l}"]`);
            if (tab) tab.style.display = l === lang ? '' : 'none';
            if (btn) {
                if (l === lang) {
                    btn.style.color = 'var(--primary)';
                    btn.style.borderBottom = '2px solid var(--primary)';
                    btn.style.marginBottom = '-2px';
                } else {
                    btn.style.color = 'var(--text-secondary)';
                    btn.style.borderBottom = 'none';
                    btn.style.marginBottom = '0';
                }
            }
        });
    },

    addProtocolStepInput(lang = 'fr', val = '') {
        const containerId = lang === 'ar' ? 'protocol-steps-ar-container'
                          : lang === 'en' ? 'protocol-steps-container'
                          : 'protocol-steps-fr-container';
        const inputClass = lang === 'ar' ? 'proto-step-ar-input'
                         : lang === 'en' ? 'proto-step-input'
                         : 'proto-step-fr-input';
        const container = document.getElementById(containerId);
        if (!container) return;
        const input = document.createElement('input');
        input.type = 'text';
        input.className = `form-control ${inputClass}`;
        const num = container.children.length + 1;
        input.placeholder = lang === 'ar' ? `الخطوة ${num}` : lang === 'fr' ? `Étape ${num}` : `Step ${num}`;
        if (lang === 'ar') input.style.textAlign = 'right';
        input.value = val;
        container.appendChild(input);
    },

    async addProtocolReqInput(itemId = '', qty = '') {
        const container = document.getElementById('protocol-reqs-container');
        try {
            if (this.state.inventoryItems.length === 0) {
                this.state.inventoryItems = await API.getInventory();
            }

            const div = document.createElement('div');
            div.className = 'flex-gap-12';
            div.innerHTML = `
                <select class="form-control proto-req-item" style="flex:2;" required>
                    <option value="">${this.escapeHTML(i18n.t('choose_product'))}</option>
                    ${this.state.inventoryItems.map(i => `<option value="${i.id}" ${i.id == itemId ? 'selected' : ''}>${this.escapeHTML(i.name)} (${this.escapeHTML(i.unit)})</option>`).join('')}
                </select>
                <input type="number" step="0.1" class="form-control proto-req-qty" style="flex:1;" placeholder="${this.escapeHTML(i18n.t('qty_placeholder'))}" required value="${this.escapeHTML(qty)}">
                <button type="button" class="btn btn-danger" style="padding:10px 14px;" onclick="this.parentElement.remove()">&times;</button>
            `;
            container.appendChild(div);
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async loadProtocolsDataAndRender() {
        try {
            const listContainer = document.getElementById('protocols-list-container');
            const protocols = await API.getProtocols();
            this.state.protocols = protocols;
            const role = this.state.currentUser.role;
            const canWriteProtocols = role === 'coordinator' || role === 'supervisor';

            if (protocols.length === 0) {
                listContainer.innerHTML = `<p style="color:var(--text-secondary);" data-i18n="no_protocols_defined">${this.escapeHTML(i18n.t('no_protocols_defined'))}</p>`;
                return;
            }

            listContainer.innerHTML = protocols.map(p => {
                // Determine which language buttons to show
                const hasFr = !!(p.name_fr);
                const hasEn = !!(p.name);
                const hasAr = !!(p.name_ar);
                // Follow saved card language or active UI language if available on this protocol
                let savedCardLangs = {};
                try { savedCardLangs = JSON.parse(localStorage.getItem('sms_proto_card_langs') || '{}'); } catch (_) {}
                const preferredLang = savedCardLangs[p.id] || i18n.currentLang || 'en';
                const defaultLang = (preferredLang === 'ar' && hasAr) ? 'ar'
                    : (preferredLang === 'fr' && hasFr) ? 'fr'
                    : (preferredLang === 'en' && hasEn) ? 'en'
                    : (hasFr ? 'fr' : (hasEn ? 'en' : 'ar'));
                const cardDir = defaultLang === 'ar' ? 'rtl' : 'ltr';

                const activeStyle = 'padding:3px 9px; font-size:11px; font-weight:700; border-radius:6px; background:var(--primary-glow); color:var(--primary); border:1px solid var(--primary); cursor:pointer;';
                const inactiveStyle = 'padding:3px 9px; font-size:11px; font-weight:700; border-radius:6px; background:transparent; color:var(--text-secondary); border:1px solid var(--border-color); cursor:pointer;';

                const langBtns = [
                    hasFr ? `<button type="button" onclick="App.switchCardLang(${p.id}, 'fr', this)" class="proto-card-lang-btn ${defaultLang === 'fr' ? 'proto-card-lang-active' : ''}" style="${defaultLang === 'fr' ? activeStyle : inactiveStyle}">FR</button>` : '',
                    hasEn ? `<button type="button" onclick="App.switchCardLang(${p.id}, 'en', this)" class="proto-card-lang-btn ${defaultLang === 'en' ? 'proto-card-lang-active' : ''}" style="${defaultLang === 'en' ? activeStyle : inactiveStyle}">EN</button>` : '',
                    hasAr ? `<button type="button" onclick="App.switchCardLang(${p.id}, 'ar', this)" class="proto-card-lang-btn ${defaultLang === 'ar' ? 'proto-card-lang-active' : ''}" style="${defaultLang === 'ar' ? activeStyle : inactiveStyle}">AR</button>` : '',
                ].filter(Boolean).join('');

                const initialName = defaultLang === 'ar' ? (p.name_ar || p.name) : (defaultLang === 'fr' ? (p.name_fr || p.name) : (p.name || p.name_fr));
                const initialDesc = defaultLang === 'ar' ? (p.description_ar || p.description || '') : (defaultLang === 'fr' ? (p.description_fr || p.description || '') : (p.description || p.description_fr || ''));
                const initialSteps = defaultLang === 'ar' ? ((p.steps_ar && p.steps_ar.length) ? p.steps_ar : p.steps)
                    : (defaultLang === 'fr' ? ((p.steps_fr && p.steps_fr.length) ? p.steps_fr : p.steps) : p.steps);

                // Embed all language data as JSON in data attributes
                const encode = v => this.escapeHTML(JSON.stringify(v));

                return `
                <div class="glass-panel" id="proto-card-${p.id}"
                    style="background:var(--bg-raised); padding:16px; position:relative;"
                    data-name-fr="${this.escapeHTML(p.name_fr || '')}"
                    data-desc-fr="${this.escapeHTML(p.description_fr || '')}"
                    data-steps-fr="${encode(p.steps_fr)}"
                    data-name-en="${this.escapeHTML(p.name || '')}"
                    data-desc-en="${this.escapeHTML(p.description || '')}"
                    data-steps-en="${encode(p.steps)}"
                    data-name-ar="${this.escapeHTML(p.name_ar || '')}"
                    data-desc-ar="${this.escapeHTML(p.description_ar || '')}"
                    data-steps-ar="${encode(p.steps_ar)}"
                    data-active-lang="${defaultLang}">

                    <div class="flex-between" style="align-items:flex-start; gap:12px;">
                        <div id="proto-card-title-${p.id}" dir="${cardDir}" style="color:var(--info); font-size:16px; font-weight:700; flex:1;">
                            ${this.escapeHTML(initialName)}
                        </div>
                        <div style="display:flex; align-items:center; gap:6px; flex-shrink:0;">
                            <div style="display:flex; gap:4px;">${langBtns}</div>
                            <div class="mono-num" style="font-size:12px; color:var(--text-secondary); white-space:nowrap; display:inline-flex; align-items:center; gap:4px;">${Icons.clock(13)} ${p.estimated_duration} <span data-i18n="min_label">${this.escapeHTML(i18n.t('min_label'))}</span></div>
                        </div>
                    </div>

                    <p id="proto-card-desc-${p.id}" dir="${cardDir}" style="font-size:13px; color:var(--text-secondary); margin-top:8px;">
                        ${this.escapeHTML(initialDesc)}
                    </p>

                    <div id="proto-card-steps-${p.id}" dir="${cardDir}" style="margin-top:12px;">
                        <span style="font-size:12px; font-weight:700; color:var(--primary);" data-i18n="steps">Steps</span>
                        <ol style="padding-inline-start:20px; font-size:12px; color:var(--text-primary); list-style-type:decimal; margin-top:4px;">
                            ${(initialSteps || []).map(s => `<li>${this.escapeHTML(s)}</li>`).join('')}
                        </ol>
                    </div>

                    ${p.requirements.length > 0 ? `
                        <div style="margin-top:12px;">
                            <span style="font-size:12px; font-weight:700; color:var(--success);" data-i18n="required_items">Required stock</span>
                            <ul style="margin-inline-start:16px; padding-inline-start:16px; font-size:12px; color:var(--text-secondary); list-style-type:disc; margin-top:4px;">
                                ${p.requirements.map(r => `<li>${this.escapeHTML(r.item_name)}: <b style="color:var(--text-primary);">${r.quantity_required} ${this.escapeHTML(r.unit)}</b></li>`).join('')}
                            </ul>
                        </div>
                    ` : ''}

                    ${canWriteProtocols ? `
                    <div style="display:flex; justify-content:flex-end; gap:8px; margin-top:16px;">
                        <button class="btn btn-secondary" style="padding:6px 12px; font-size:12px;" onclick="App.editProtocol(${p.id})" data-i18n="btn_edit">Edit</button>
                        <button class="btn btn-danger" style="padding:6px 12px; font-size:12px;" onclick="App.deleteProtocol(${p.id})" data-i18n="btn_delete">Delete</button>
                    </div>
                    ` : ''}
                </div>`;
            }).join('');

            i18n.translateDOM();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    switchCardLang(protoId, lang, btn) {
        const card = document.getElementById(`proto-card-${protoId}`);
        if (!card) return;
        card.dataset.activeLang = lang;
        try {
            const saved = JSON.parse(localStorage.getItem('sms_proto_card_langs') || '{}');
            saved[protoId] = lang;
            localStorage.setItem('sms_proto_card_langs', JSON.stringify(saved));
        } catch (_) {}
        const isRtl = lang === 'ar';

        // Update title
        const titleEl = document.getElementById(`proto-card-title-${protoId}`);
        if (titleEl) {
            titleEl.textContent = card.dataset[`name${lang.charAt(0).toUpperCase() + lang.slice(1)}`] || '';
            titleEl.dir = isRtl ? 'rtl' : 'ltr';
            titleEl.style.textAlign = isRtl ? 'right' : 'left';
        }
        // Update description
        const descEl = document.getElementById(`proto-card-desc-${protoId}`);
        if (descEl) {
            descEl.textContent = card.dataset[`desc${lang.charAt(0).toUpperCase() + lang.slice(1)}`] || '';
            descEl.dir = isRtl ? 'rtl' : 'ltr';
            descEl.style.textAlign = isRtl ? 'right' : 'left';
        }
        // Update steps
        const stepsEl = document.getElementById(`proto-card-steps-${protoId}`);
        if (stepsEl) {
            let stepsArr = [];
            try { stepsArr = JSON.parse(card.dataset[`steps${lang.charAt(0).toUpperCase() + lang.slice(1)}`] || '[]'); } catch(e) {}
            stepsEl.dir = isRtl ? 'rtl' : 'ltr';
            stepsEl.innerHTML = `
                <span style="font-size:12px; font-weight:700; color:var(--primary);">${isRtl ? 'الخطوات:' : lang === 'fr' ? 'Étapes :' : 'Steps:'}</span>
                <ol style="padding-inline-start:20px; font-size:12px; color:var(--text-primary); list-style-type:decimal; margin-top:4px;" dir="${isRtl ? 'rtl' : 'ltr'}">
                    ${stepsArr.map(s => `<li>${this.escapeHTML(s)}</li>`).join('')}
                </ol>`;
        }
        // Update language button styles
        card.querySelectorAll('.proto-card-lang-btn').forEach(b => {
            const isActive = b === btn;
            b.style.background = isActive ? 'var(--primary-glow)' : 'transparent';
            b.style.color = isActive ? 'var(--primary)' : 'var(--text-secondary)';
            b.style.borderColor = isActive ? 'var(--primary)' : 'var(--border-color)';
        });
    },

    async handleCreateProtocol(e) {
        e.preventDefault();
        const id = document.getElementById('proto-id').value;
        const estimated_duration = document.getElementById('proto-duration').value;

        // French
        const name_fr = (document.getElementById('proto-name-fr')?.value || '').trim();
        const description_fr = (document.getElementById('proto-desc-fr')?.value || '').trim();
        const steps_fr = Array.from(document.querySelectorAll('.proto-step-fr-input')).map(i => i.value.trim()).filter(Boolean);

        // English
        const name = (document.getElementById('proto-name')?.value || '').trim();
        const description = (document.getElementById('proto-desc')?.value || '').trim();
        const steps = Array.from(document.querySelectorAll('.proto-step-input')).map(i => i.value.trim()).filter(Boolean);

        // Arabic
        const name_ar = (document.getElementById('proto-name-ar')?.value || '').trim();
        const description_ar = (document.getElementById('proto-desc-ar')?.value || '').trim();
        const steps_ar = Array.from(document.querySelectorAll('.proto-step-ar-input')).map(i => i.value.trim()).filter(Boolean);

        const canonicalName = name || name_fr || name_ar;
        const canonicalDesc = description || description_fr || description_ar;
        const canonicalSteps = steps.length ? steps : (steps_fr.length ? steps_fr : steps_ar);

        if (!canonicalName || !canonicalSteps.length || !estimated_duration) {
            this.showToast(i18n.t('toast_protocol_required_fr'), 'error');
            return;
        }

        const requirements = [];
        document.querySelectorAll('#protocol-reqs-container > div').forEach(div => {
            const item_id = div.querySelector('.proto-req-item')?.value;
            const quantity_required = div.querySelector('.proto-req-qty')?.value;
            if (item_id && quantity_required) requirements.push({ item_id, quantity_required });
        });

        const payload = {
            name: canonicalName, description: canonicalDesc, steps: canonicalSteps,
            estimated_duration,
            name_fr: name_fr || null, description_fr: description_fr || null, steps_fr: steps_fr.length ? steps_fr : [],
            name_ar: name_ar || null, description_ar: description_ar || null, steps_ar: steps_ar.length ? steps_ar : [],
            requirements
        };

        try {
            if (id) {
                await API.updateProtocol(id, payload);
                this.showToast(i18n.t('toast_protocol_updated'));
            } else {
                await API.createProtocol(payload);
                this.showToast(i18n.t('toast_protocol_created'));
            }
            this.resetProtocolForm();
            this.loadProtocolsDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    editProtocol(protoId) {
        const proto = this.state.protocols.find(p => p.id === protoId);
        if (!proto) return;

        document.getElementById('proto-id').value = proto.id;
        document.getElementById('proto-duration').value = proto.estimated_duration;

        // French fields
        if (document.getElementById('proto-name-fr')) document.getElementById('proto-name-fr').value = proto.name_fr || '';
        if (document.getElementById('proto-desc-fr')) document.getElementById('proto-desc-fr').value = proto.description_fr || '';
        const frContainer = document.getElementById('protocol-steps-fr-container');
        if (frContainer) {
            frContainer.innerHTML = '';
            const frSteps = proto.steps_fr && proto.steps_fr.length ? proto.steps_fr : [];
            frSteps.forEach(s => this.addProtocolStepInput('fr', s));
            if (!frSteps.length) this.addProtocolStepInput('fr');
        }

        // English fields
        if (document.getElementById('proto-name')) document.getElementById('proto-name').value = proto.name || '';
        if (document.getElementById('proto-desc')) document.getElementById('proto-desc').value = proto.description || '';
        const enContainer = document.getElementById('protocol-steps-container');
        if (enContainer) {
            enContainer.innerHTML = '';
            const enSteps = proto.steps && proto.steps.length ? proto.steps : [];
            enSteps.forEach(s => this.addProtocolStepInput('en', s));
            if (!enSteps.length) this.addProtocolStepInput('en');
        }

        // Arabic fields
        if (document.getElementById('proto-name-ar')) document.getElementById('proto-name-ar').value = proto.name_ar || '';
        if (document.getElementById('proto-desc-ar')) document.getElementById('proto-desc-ar').value = proto.description_ar || '';
        const arContainer = document.getElementById('protocol-steps-ar-container');
        if (arContainer) {
            arContainer.innerHTML = '';
            const arSteps = proto.steps_ar && proto.steps_ar.length ? proto.steps_ar : [];
            arSteps.forEach(s => this.addProtocolStepInput('ar', s));
            if (!arSteps.length) this.addProtocolStepInput('ar');
        }

        // Load requirements
        const reqsContainer = document.getElementById('protocol-reqs-container');
        reqsContainer.innerHTML = '';
        proto.requirements.forEach(r => this.addProtocolReqInput(r.item_id, r.quantity_required));

        // Toggle form state
        document.getElementById('protocol-form-title').setAttribute('data-i18n', 'btn_edit');
        document.getElementById('proto-submit-btn').setAttribute('data-i18n', 'btn_save');

        // Open panel and switch to the active UI language tab
        const panel = document.getElementById('add-protocol-panel');
        if (panel && panel.style.display === 'none') this.toggleAddProtocolPanel();
        this.switchProtoTab(['fr', 'en', 'ar'].includes(i18n.currentLang) ? i18n.currentLang : 'en');

        i18n.translateDOM();
    },

    resetProtocolForm() {
        document.getElementById('proto-id').value = '';
        document.getElementById('proto-duration').value = '';

        // Clear FR
        if (document.getElementById('proto-name-fr')) document.getElementById('proto-name-fr').value = '';
        if (document.getElementById('proto-desc-fr')) document.getElementById('proto-desc-fr').value = '';
        const frC = document.getElementById('protocol-steps-fr-container');
        if (frC) frC.innerHTML = '<input type="text" class="form-control proto-step-fr-input" required placeholder="Étape 1">';

        // Clear EN
        if (document.getElementById('proto-name')) document.getElementById('proto-name').value = '';
        if (document.getElementById('proto-desc')) document.getElementById('proto-desc').value = '';
        const enC = document.getElementById('protocol-steps-container');
        if (enC) enC.innerHTML = '<input type="text" class="form-control proto-step-input" placeholder="Step 1">';

        // Clear AR
        if (document.getElementById('proto-name-ar')) document.getElementById('proto-name-ar').value = '';
        if (document.getElementById('proto-desc-ar')) document.getElementById('proto-desc-ar').value = '';
        const arC = document.getElementById('protocol-steps-ar-container');
        if (arC) arC.innerHTML = '<input type="text" class="form-control proto-step-ar-input" placeholder="الخطوة 1" style="text-align:right;">';

        // Clear requirements
        const reqsEl = document.getElementById('protocol-reqs-container');
        if (reqsEl) reqsEl.innerHTML = '';

        document.getElementById('protocol-form-title').setAttribute('data-i18n', 'btn_add');
        document.getElementById('proto-submit-btn').setAttribute('data-i18n', 'btn_add');

        // Switch back to FR tab and collapse panel
        this.switchProtoTab('fr');
        const panel = document.getElementById('add-protocol-panel');
        if (panel) {
            panel.style.display = 'none';
            const btn = document.getElementById('toggle-add-protocol-btn');
            if (btn) btn.textContent = '+';
        }

        i18n.translateDOM();
    },

    async deleteProtocol(protoId) {
        if (!confirm(i18n.t('confirm_delete_protocol'))) return;
        try {
            await API.deleteProtocol(protoId);
            this.showToast(i18n.t('toast_protocol_deleted'));
            this.loadProtocolsDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    // --- 5. Inventory Management View ---
    async renderInventoryView() {
        const container = document.getElementById('view-content');
        const role = this.state.currentUser.role;

        let formHTML = '';
        let toggleButtonHTML = '';
        if (role === 'coordinator' || role === 'supervisor') {
            toggleButtonHTML = `
                <button
                    id="toggle-add-inventory-btn"
                    onclick="App.toggleAddInventoryPanel()"
                    class="btn btn-primary"
                    style="width:36px; height:36px; padding:0; font-size:22px; line-height:1; border-radius:50%; display:flex; align-items:center; justify-content:center; flex-shrink:0;"
                    title="Register Material/Product"
                >+</button>
            `;
            formHTML = `
                <!-- Collapsible Add Inventory Form -->
                <div id="add-inventory-panel" style="display:none; margin-bottom:24px; padding:20px; background:var(--bg-raised); border-radius:12px; border:1px solid var(--border-color);">
                    <h4 data-i18n="btn_add" style="margin-bottom:16px;">Register Material / Product</h4>
                    <form onsubmit="App.handleCreateInventoryItem(event)">
                        <div class="form-group">
                            <label data-i18n="name_label">Name</label>
                            <input type="text" id="inv-name" class="form-control" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="category">Category</label>
                            <select id="inv-category" class="form-control" required>
                                <option value="chemical" data-i18n="chemical">Chemical Product</option>
                                <option value="consumable" data-i18n="consumable">Consumable</option>
                                <option value="equipment" data-i18n="equipment">Cleaning Tool / Equipment</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="stock">Initial Stock</label>
                            <input type="number" step="0.1" id="inv-stock" class="form-control" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="min_stock">Min Stock Warning Level</label>
                            <input type="number" step="0.1" id="inv-min-stock" class="form-control" required>
                        </div>
                        <div class="form-group">
                            <label data-i18n="unit">Measurement Unit</label>
                            <input type="text" id="inv-unit" class="form-control" placeholder="L, kg, units, rolls" required>
                        </div>
                        <div style="display:flex; gap:12px;">
                            <button type="submit" class="btn btn-primary" style="flex:1;" data-i18n="btn_add">Register Item</button>
                            <button type="button" class="btn btn-secondary" style="flex:0 0 auto;" onclick="App.toggleAddInventoryPanel()" data-i18n="btn_cancel">Cancel</button>
                        </div>
                    </form>
                </div>
            `;
        }

        container.innerHTML = `
            <div class="glass-panel">
                <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:24px;">
                    <div style="display:flex; align-items:center; gap:16px;">
                        <h3 data-i18n="inventory_title" style="margin:0;">Inventory Stock</h3>
                        ${toggleButtonHTML}
                    </div>
                    ${(role === 'coordinator' || role === 'supervisor') ? `
                        <div style="display:flex; gap:8px;">
                            <button class="btn btn-primary" onclick="App.exportInventoryToExcel()" data-i18n="btn_export_catalog" style="padding:6px 12px; font-size:12px;">Export Catalog</button>
                            <button class="btn btn-secondary" onclick="App.exportConsumptionsToExcel()" data-i18n="btn_export_consumptions" style="padding:6px 12px; font-size:12px;">Export Consumptions</button>
                        </div>
                    ` : ''}
                </div>
                
                ${formHTML}
                
                <!-- Search & Filters Toolbar -->
                <div class="filters-bar" style="display:flex; gap:16px; flex-wrap:wrap; background:var(--bg-raised); padding:16px; border-radius:12px; border:1px solid var(--border-color); margin-bottom:20px;">
                    <div style="display:flex; gap:12px; flex:1; min-width:240px; flex-wrap:wrap;">
                        <!-- Search input -->
                        <div style="flex:2; min-width:180px;">
                            <input type="text" id="inventory-search" class="form-control" data-i18n-placeholder="search_product_placeholder" placeholder="Search by product name..." oninput="App.filterInventoryList()" style="padding: 6px 12px; height: 38px;">
                        </div>
                        <!-- Category Filter -->
                        <div style="flex:1; min-width:160px;">
                            <select id="inventory-filter-category" class="form-control" onchange="App.filterInventoryList()" style="padding: 6px 12px; height: 38px;">
                                <option value="" data-i18n="filter_all_categories">All Categories</option>
                                <option value="chemical" data-i18n="chemical">Chemical Product</option>
                                <option value="consumable" data-i18n="consumable">Consumable</option>
                                <option value="equipment" data-i18n="equipment">Cleaning Tool / Equipment</option>
                            </select>
                        </div>
                        <!-- Stock Level Filter -->
                        <div style="flex:1; min-width:160px;">
                            <select id="inventory-filter-stock" class="form-control" onchange="App.filterInventoryList()" style="padding: 6px 12px; height: 38px;">
                                <option value="" data-i18n="filter_all_stocks">All Stock Levels</option>
                                <option value="low" data-i18n="filter_low_stock_only">Low Stock Only</option>
                                <option value="optimal" data-i18n="filter_optimal_stock_only">Optimal Stock</option>
                            </select>
                        </div>
                    </div>
                </div>

                <div class="table-container">
                    <table id="inventory-table">
                        <thead>
                            <tr>
                                <th data-i18n="name_label">Product Name</th>
                                <th data-i18n="category">Category</th>
                                <th data-i18n="stock">Current Stock</th>
                                <th data-i18n="action">Action</th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr><td colspan="4" data-i18n="loading">Loading...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>
            
            <div class="glass-panel mt-24">
                <h3 data-i18n="stock_movement_logs">Stock movement history</h3>
                <div class="table-container" style="margin-top:16px;">
                    <table id="inventory-logs-table">
                        <thead>
                            <tr>
                                <th data-i18n="name_label">Product</th>
                                <th data-i18n="log_quantity">Qty</th>
                                <th data-i18n="log_user">User</th>
                                <th data-i18n="notes">Reason / Notes</th>
                                <th data-i18n="created_at">Date</th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr><td colspan="5" data-i18n="loading">Loading...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>
            
            <!-- Stock Adjustment Modal -->
            <div class="modal-backdrop" id="adjust-stock-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="adjust_stock_title">Adjust Stock Level</h3>
                        <button class="modal-close" onclick="document.getElementById('adjust-stock-modal').style.display='none'">&times;</button>
                    </div>
                    <form onsubmit="App.handleAdjustStock(event)">
                        <input type="hidden" id="adjust-item-id">
                        <div class="form-group">
                            <label data-i18n="name_label">Item</label>
                            <input type="text" id="adjust-item-name" class="form-control" readonly>
                        </div>
                        <div class="form-group">
                            <label data-i18n="qty_change">Quantity Change</label>
                            <input type="number" step="0.1" id="adjust-item-qty" class="form-control" required placeholder="+50 / -10">
                        </div>
                        <div class="form-group">
                            <label data-i18n="notes">Reason for Adjustment</label>
                            <input type="text" id="adjust-item-notes" class="form-control" data-i18n-placeholder="adjust_notes_placeholder" placeholder="Restocking / Cleaning spill" required>
                        </div>
                        <button type="submit" class="btn btn-primary" data-i18n="btn_confirm">Apply Adjustment</button>
                    </form>
                </div>
            </div>
        `;

        await this.loadInventoryDataAndRender();
        i18n.translateDOM();
    },

    filterInventoryList() {
        const query = (document.getElementById('inventory-search')?.value || '').toLowerCase().trim();
        const category = document.getElementById('inventory-filter-category')?.value || '';
        const stockFilter = document.getElementById('inventory-filter-stock')?.value || '';

        const tableBody = document.querySelector('#inventory-table tbody');
        if (!tableBody) return;

        const role = this.state.currentUser.role;
        const items = this.state.inventoryItems || [];

        const filteredItems = items.filter(i => {
            const matchesQuery = i.name.toLowerCase().includes(query);
            const matchesCategory = category === '' || i.category === category;
            const isLow = i.stock <= i.min_stock;
            const matchesStock = stockFilter === '' || 
                                 (stockFilter === 'low' && isLow) || 
                                 (stockFilter === 'optimal' && !isLow);

            return matchesQuery && matchesCategory && matchesStock;
        });

        if (filteredItems.length === 0) {
            tableBody.innerHTML = `<tr><td colspan="4" style="text-align:center; color:var(--text-secondary);" data-i18n="no_matching_items">No matching items found</td></tr>`;
            if (window.i18n) window.i18n.translateDOM();
            return;
        }

        tableBody.innerHTML = filteredItems.map(i => {
            const isLow = i.stock <= i.min_stock;
            return `
                <tr style="${isLow ? 'background: var(--danger-glow);' : ''}">
                    <td>
                        <div style="font-weight:600;"><bdi>${this.escapeHTML(i.name)}</bdi></div>
                        ${isLow ? `<span class="text-danger" style="font-size:11px; font-weight:700;"><span data-i18n="alert_low_stock">Low Stock</span>: ≤ ${i.min_stock} ${this.escapeHTML(i.unit)}</span>` : ''}
                    </td>
                    <td data-label="${this.escapeHTML(i18n.t('category'))}"><span style="font-size:13px; color:var(--text-secondary);">${this.escapeHTML(i18n.t(i.category))}</span></td>
                    <td data-label="${this.escapeHTML(i18n.t('stock'))}"><span class="mono-num" style="font-weight:bold; font-size:16px; color:var(--text-primary);">${i.stock} ${this.escapeHTML(i.unit)}</span></td>
                    <td data-label="${this.escapeHTML(i18n.t('action'))}">
                        ${(role === 'coordinator' || role === 'supervisor') ? `
                            <div style="display:flex; gap:8px; flex-wrap:wrap;">
                                <button class="btn btn-secondary" style="padding:6px 12px; font-size:12px;" onclick="App.openAdjustStockModal(${i.id})" data-i18n="btn_adjust">Adjust</button>
                                <button class="btn btn-danger" style="padding:6px 12px; font-size:12px;" onclick="App.deleteInventoryItem(${i.id})" data-i18n="btn_delete">Delete</button>
                            </div>
                        ` : ''}
                    </td>
                </tr>
            `;
        }).join('');

        if (window.i18n) window.i18n.translateDOM();
    },

    async loadInventoryDataAndRender() {
        try {
            const items = await API.getInventory();
            this.state.inventoryItems = items;
            this.filterInventoryList();

            // Load logs
            const logsBody = document.querySelector('#inventory-logs-table tbody');
            const logs = await API.getInventoryLogs();
            logsBody.innerHTML = logs.map(l => `
                <tr>
                    <td data-label="${this.escapeHTML(i18n.t('name_label'))}"><bdi>${this.escapeHTML(l.item_name)}</bdi></td>
                    <td data-label="${this.escapeHTML(i18n.t('log_quantity'))}" class="text-${l.quantity < 0 ? 'danger' : 'success'} mono-num" style="font-weight:600;">
                        ${l.quantity > 0 ? '+' : ''}${l.quantity} ${this.escapeHTML(l.unit)}
                    </td>
                    <td data-label="${this.escapeHTML(i18n.t('log_user'))}"><bdi>${this.escapeHTML(l.user_name || i18n.t('system_label'))}</bdi></td>
                    <td data-label="${this.escapeHTML(i18n.t('notes'))}"><bdi>${this.escapeHTML(l.notes || '')}</bdi></td>
                    <td data-label="${this.escapeHTML(i18n.t('created_at'))}" class="mono-num">${this.escapeHTML(new Date(l.created_at).toLocaleString(i18n.currentLang))}</td>
                </tr>
            `).join('');

            i18n.translateDOM();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleCreateInventoryItem(e) {
        e.preventDefault();
        const name = document.getElementById('inv-name').value;
        const category = document.getElementById('inv-category').value;
        const stock = document.getElementById('inv-stock').value;
        const min_stock = document.getElementById('inv-min-stock').value;
        const unit = document.getElementById('inv-unit').value;

        try {
            await API.createInventoryItem({ name, category, stock, min_stock, unit });
            this.showToast(i18n.t('toast_inventory_added'));
            document.getElementById('inv-name').value = '';
            document.getElementById('inv-stock').value = '';
            document.getElementById('inv-min-stock').value = '';
            document.getElementById('inv-unit').value = '';
            this.toggleAddInventoryPanel();
            this.loadInventoryDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    openAdjustStockModal(itemId) {
        const item = this.state.inventoryItems.find(i => i.id === itemId);
        if (!item) return;

        document.getElementById('adjust-item-id').value = item.id;
        document.getElementById('adjust-item-name').value = item.name;
        document.getElementById('adjust-item-qty').value = '';
        document.getElementById('adjust-item-notes').value = '';

        document.getElementById('adjust-stock-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    async handleAdjustStock(e) {
        e.preventDefault();
        const id = document.getElementById('adjust-item-id').value;
        const qty = document.getElementById('adjust-item-qty').value;
        const notes = document.getElementById('adjust-item-notes').value;

        try {
            await API.adjustStock(id, qty, notes);
            this.showToast(i18n.t('toast_stock_adjusted'));
            document.getElementById('adjust-stock-modal').style.display = 'none';
            this.loadInventoryDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async deleteInventoryItem(itemId) {
        if (!confirm(i18n.t('confirm_delete_inventory'))) return;
        try {
            await API.deleteInventoryItem(itemId);
            this.showToast(i18n.t('toast_inventory_deleted'));
            this.loadInventoryDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    // --- 6. Tasks Workflow View ---
    async renderTasksView() {
        const container = document.getElementById('view-content');
        const role = this.state.currentUser.role;

        let formHTML = '';
        let toggleButtonHTML = '';
        if (role === 'coordinator' || role === 'supervisor') {
            toggleButtonHTML = `
                <button
                    id="toggle-add-task-btn"
                    onclick="App.toggleAddTaskPanel()"
                    class="btn btn-primary"
                    style="width:36px; height:36px; padding:0; font-size:22px; line-height:1; border-radius:50%; display:flex; align-items:center; justify-content:center; flex-shrink:0;"
                    title="Assign New Task"
                >+</button>
            `;
            formHTML = `
                <!-- Collapsible Add Task Form -->
                <div id="add-task-panel" style="display:none; margin-bottom:24px; padding:20px; background:var(--bg-raised); border-radius:12px; border:1px solid var(--border-color);">
                    <h4 data-i18n="btn_assign_task" style="margin-bottom:16px;">Create & Assign Sanitation Task</h4>
                    <form onsubmit="App.handleCreateTask(event)">
                        <!-- Dynamic Facility Cascade Container -->
                        <div id="task-facility-cascade-container"></div>
                        <input type="hidden" id="task-node" required>

                        <div class="form-group">
                            <label data-i18n="select_protocol">Protocol</label>
                            <select id="task-protocol" class="form-control" required></select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="assignee">Assignee (Worker / Supervisor)</label>
                            <select id="task-worker" class="form-control" required></select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="assigned_supervisor">Assigned Supervisor</label>
                            <select id="task-supervisor" class="form-control" required></select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="location_image_label">Location Image (Optional photo to guide worker)</label>
                            <div class="photo-uploader-box" onclick="document.getElementById('task-location-file').click()" style="min-height: 100px; padding: 16px;">
                                ${Icons.camera(20)}
                                <span style="font-size:12px; color:var(--text-secondary);" data-i18n="upload_location_photo">Upload Location Photo</span>
                                <img id="task-location-preview" class="photo-preview-img" style="display:none;">
                            </div>
                            <input type="file" id="task-location-file" style="display:none;" accept="image/*" capture="environment" onchange="App.handlePhotoUpload(this, 'task-location-preview', 'task-location-data')">
                            <input type="hidden" id="task-location-data">
                        </div>
                        <div style="display:flex; gap:12px; margin-top:20px;">
                            <button type="submit" class="btn btn-primary" style="flex:1;" data-i18n="btn_assign_task">Assign Task</button>
                            <button type="button" class="btn btn-secondary" style="flex:0 0 auto;" onclick="App.toggleAddTaskPanel()" data-i18n="btn_cancel">Cancel</button>
                        </div>
                    </form>
                </div>
            `;
        }

        container.innerHTML = `
            <div class="glass-panel">
                <div style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:12px; margin-bottom:24px;">
                    <div style="display:flex; align-items:center; gap:16px;">
                        <h3 data-i18n="tasks_title" style="margin:0;">Sanitation Task List</h3>
                        ${toggleButtonHTML}
                    </div>
                    ${role === 'coordinator' || role === 'supervisor' ? `
                        <button class="btn btn-secondary" onclick="App.exportTasksToExcel()" style="padding:6px 12px; font-size:12px;" data-i18n="btn_export_tasks">Export Tasks</button>
                    ` : ''}
                </div>
                
                ${formHTML}
                
                <div id="tasks-list-container" style="display:flex; flex-direction:column; gap:16px;">
                    <span data-i18n="loading">Loading...</span>
                </div>
            </div>
            
            <!-- Complete Task Dialog Modal -->
            <div class="modal-backdrop" id="task-completion-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="btn_complete">Complete Task</h3>
                        <button class="modal-close" onclick="App.closeTaskCompletionModal()">&times;</button>
                    </div>
                    
                    <!-- Live Shift Timer -->
                    <div style="display:flex; justify-content:center; margin-bottom:20px;">
                        <div class="timer-badge timer-badge-green">
                            ${Icons.clock(15)} <span data-i18n="task_timer">Timer</span>: <span id="modal-timer-text">00:00:00</span>
                        </div>
                    </div>
                    
                    <form onsubmit="App.handleSubmitTaskCompletion(event)">
                        <input type="hidden" id="complete-task-id">
                        
                        <!-- Protocol checklist -->
                        <div class="form-group">
                            <label style="font-weight:700;" data-i18n="steps">Required Protocol Checklist</label>
                            <div id="complete-task-steps" class="protocol-steps-list"></div>
                        </div>
                        
                        <!-- Material consumption auto-filled quantities -->
                        <div class="form-group">
                            <label style="font-weight:700;" data-i18n="recorded_consumptions">Quantities Consumed</label>
                            <div id="complete-task-consumptions" style="display:flex; flex-direction:column; gap:12px; margin-top:8px;"></div>
                        </div>

                        <!-- Additional materials used -->
                        <div class="form-group">
                            <label style="font-weight:700;" data-i18n="additional_materials">Additional Products/Chemicals Used</label>
                            <div id="additional-consumptions" style="display:flex; flex-direction:column; gap:12px; margin-top:8px;"></div>
                            <button type="button" class="btn btn-secondary" onclick="App.addConsumptionRow()" style="margin-top:8px; width:fit-content; font-size:12px; padding:6px 12px;" data-i18n="add_product_used">+ Add Product Used</button>
                        </div>
                        
                        <!-- Photos before and after -->
                        <div class="grid-2 form-group">
                            <div>
                                <label data-i18n="upload_before">Photo Before</label>
                                <div style="position:relative; width:100%; height:150px; background:var(--bg-deep); border:1px solid var(--border-color); border-radius:10px; overflow:hidden;">
                                    <img id="completion-preview-before" style="width:100%; height:100%; object-fit:cover;">
                                </div>
                            </div>
                            <div>
                                <label data-i18n="upload_after">Photo After</label>
                                <div class="photo-uploader-box" onclick="document.getElementById('file-after').click()">
                                    ${Icons.camera(20)}
                                    <span style="font-size:12px;" data-i18n="upload_after">Upload Photo</span>
                                    <img id="preview-after" class="photo-preview-img" style="display:none;">
                                </div>
                                <input type="file" id="file-after" style="display:none;" accept="image/*" capture="environment" onchange="App.handlePhotoUpload(this, 'preview-after', 'data-after')">
                                <input type="hidden" id="data-after">
                            </div>
                        </div>
                        
                        <!-- Remarks -->
                        <div class="form-group">
                            <label data-i18n="task_notes">Comments / Observations</label>
                            <textarea id="complete-task-notes" class="form-control" rows="2" data-i18n-placeholder="describe_operations_placeholder" placeholder="Describe operations..."></textarea>
                        </div>
                        
                        <button type="submit" class="btn btn-primary" style="width:100%;" data-i18n="btn_complete">Complete & Log Task</button>
                    </form>
                </div>
            </div>
            
            <!-- Quality Validation Modal (Validator/Maintenance Rep Review) -->
            <div class="modal-backdrop" id="task-validation-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="audit_validation_title">Sanitation Audit Validation</h3>
                        <button class="modal-close" onclick="document.getElementById('task-validation-modal').style.display='none'">&times;</button>
                    </div>
                    <div>
                        <input type="hidden" id="validate-task-id">
                        
                        <div class="grid-2 form-group">
                            <div>
                                <label data-i18n="upload_before">Photo Before Cleaning</label>
                                <div style="position:relative; width:100%; height:150px; background:var(--bg-deep); border:1px solid var(--border-color); border-radius:10px; overflow:hidden;">
                                    <img id="validate-preview-before" style="width:100%; height:100%; object-fit:cover;">
                                </div>
                            </div>
                            <div>
                                <label data-i18n="upload_after">Photo After Cleaning</label>
                                <div style="position:relative; width:100%; height:150px; background:var(--bg-deep); border:1px solid var(--border-color); border-radius:10px; overflow:hidden;">
                                    <img id="validate-preview-after" style="width:100%; height:100%; object-fit:cover;">
                                </div>
                            </div>
                        </div>
                        
                        <div class="form-group">
                            <label data-i18n="recorded_consumptions">Product Consumed</label>
                            <div id="validate-consumptions-list" style="font-size:14px; background:var(--bg-raised); border:1px solid var(--border-color); padding:12px; border-radius:10px;"></div>
                        </div>
                        
                        <div class="form-group">
                            <label data-i18n="task_notes">Worker Comments</label>
                            <div id="validate-worker-notes" style="font-size:14px; background:var(--bg-raised); border:1px solid var(--border-color); padding:12px; border-radius:10px; min-height:40px;"></div>
                        </div>
                        
                        <div class="form-group" id="rejection-reason-container" style="display:none;">
                            <label data-i18n="rejection_reason">Rejection Reason</label>
                            <textarea id="validate-reject-reason" class="form-control" rows="2" data-i18n-placeholder="rejection_reason_placeholder" placeholder="Write details why it failed..."></textarea>
                        </div>
                        
                        <div class="flex-between">
                            <button type="button" class="btn btn-success" onclick="App.submitTaskValidationDecision(true)" data-i18n="btn_approve">Approve Task</button>
                            <button type="button" class="btn btn-danger" id="btn-show-reject" onclick="App.toggleRejectionInput()" data-i18n="btn_reject">Reject Task</button>
                            <button type="button" class="btn btn-danger" id="btn-submit-reject" style="display:none;" onclick="App.submitTaskValidationDecision(false)" data-i18n="btn_reject">Confirm Rejection</button>
                        </div>
                    </div>
                </div>
            </div>

            <!-- Edit Task Modal -->
            <div class="modal-backdrop" id="edit-task-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="edit_task_title">Edit Sanitation Task</h3>
                        <button class="modal-close" onclick="App.closeEditTaskModal()">&times;</button>
                    </div>
                    <form onsubmit="App.handleSubmitEditTask(event)">
                        <input type="hidden" id="edit-task-id">
                        
                        <!-- Dynamic Facility Cascade Container -->
                        <div id="edit-task-facility-cascade-container"></div>
                        <input type="hidden" id="edit-task-node" required>

                        <div class="form-group">
                            <label data-i18n="select_protocol">Protocol</label>
                            <select id="edit-task-protocol" class="form-control" required></select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="assignee">Assignee (Worker / Supervisor)</label>
                            <select id="edit-task-worker" class="form-control" required></select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="assigned_supervisor">Assigned Supervisor</label>
                            <select id="edit-task-supervisor" class="form-control" required></select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="status">Status</label>
                            <select id="edit-task-status" class="form-control" required>
                                <option value="assigned" data-i18n="task_status_assigned">Assigned</option>
                                <option value="accepted" data-i18n="task_status_accepted">Accepted</option>
                                <option value="in_progress" data-i18n="task_status_in_progress">In Progress</option>
                                <option value="pending_validation" data-i18n="task_status_pending_validation">Pending Validation</option>
                                <option value="completed" data-i18n="task_status_completed">Completed</option>
                                <option value="rejected" data-i18n="task_status_rejected">Rejected</option>
                            </select>
                        </div>
                        <div class="form-group">
                            <label data-i18n="location_image_label">Location Image (Photo to guide worker)</label>
                            <div style="margin-bottom:8px;">
                                <img id="edit-location-preview-existing" style="max-width:150px; max-height:100px; display:none; border-radius:8px; border:1px solid var(--border-color); object-fit: cover;">
                            </div>
                            <div class="photo-uploader-box" onclick="document.getElementById('edit-task-location-file').click()" style="min-height: 100px; padding: 16px;">
                                ${Icons.camera(20)}
                                <span style="font-size:12px; color:var(--text-secondary);" data-i18n="upload_new_location_photo">Upload New Location Photo</span>
                                <img id="edit-location-preview" class="photo-preview-img" style="display:none;">
                            </div>
                            <input type="file" id="edit-task-location-file" style="display:none;" accept="image/*" capture="environment" onchange="App.handlePhotoUpload(this, 'edit-location-preview', 'edit-task-location-data')">
                            <input type="hidden" id="edit-task-location-data">
                        </div>
                        
                        <div style="display:flex; gap:12px; margin-top:20px;">
                            <button type="submit" class="btn btn-primary" style="flex:1;" data-i18n="btn_save">Save Changes</button>
                            <button type="button" class="btn btn-secondary" onclick="App.closeEditTaskModal()" data-i18n="btn_cancel">Cancel</button>
                        </div>
                    </form>
                </div>
            </div>

            <!-- View Protocol Details Modal -->
            <div class="modal-backdrop" id="task-protocol-details-modal">
                <div class="glass-panel modal-content">
                    <div class="modal-header">
                        <h3 data-i18n="protocol_details_title">Sanitation Protocol Details</h3>
                        <button class="modal-close" onclick="document.getElementById('task-protocol-details-modal').style.display='none'">&times;</button>
                    </div>
                    <div style="display: flex; flex-direction: column; gap: 16px;">
                        <div>
                            <h4 id="proto-modal-name" style="color:var(--info); font-size:18px; margin-bottom:8px; font-weight:700;"></h4>
                            <p id="proto-modal-desc" style="color:var(--text-secondary); font-size:14px; line-height: 1.4;"></p>
                        </div>
                        
                        <div class="form-group" style="margin: 0;">
                            <label>${Icons.clock(14)} <span data-i18n="estimated_duration">Estimated Duration</span></label>
                            <div id="proto-modal-duration" class="mono-num" style="font-size:14px; color:var(--text-primary);"></div>
                        </div>
                        
                        <div class="form-group" style="margin: 0;">
                            <label>${Icons.protocols(14)} <span data-i18n="steps">Execution Steps</span></label>
                            <div id="proto-modal-steps"></div>
                        </div>
                        
                        <div class="form-group" style="margin: 0;">
                            <label>${Icons.flask(14)} <span data-i18n="required_items">Required Chemicals & Materials</span></label>
                            <div id="proto-modal-requirements"></div>
                        </div>
                        
                        <button class="btn btn-secondary" style="width:100%; margin-top:12px;" onclick="document.getElementById('task-protocol-details-modal').style.display='none'" data-i18n="btn_close">Close</button>
                    </div>
                </div>
            </div>

            <!-- Image Zoom Modal -->
            <div id="image-zoom-modal" class="modal-backdrop" onclick="this.style.display='none'" style="z-index: 20000;">
                <div style="position:relative; max-width:90%; max-height:90%; display: flex; align-items: center; justify-content: center;">
                    <img id="zoom-modal-img" style="max-width:100%; max-height:90vh; border-radius:12px; box-shadow:0 0 32px rgba(0,0,0,0.8); border:2px solid var(--border-color); object-fit:contain;">
                </div>
            </div>
        `;

        await this.loadTasksViewDataAndRender();
        i18n.translateDOM();
    },

    toggleRejectionInput() {
        document.getElementById('rejection-reason-container').style.display = 'block';
        document.getElementById('btn-show-reject').style.display = 'none';
        document.getElementById('btn-submit-reject').style.display = 'inline-flex';
    },

    async loadTasksViewDataAndRender() {
        try {
            const role = this.state.currentUser.role;

            // Populate selector lists for supervisor creation
            if (role === 'coordinator' || role === 'supervisor') {
                const nodes = await API.getFacilityHierarchy();
                this.state.facilityNodes = nodes;
                this.renderFacilityCascade('task-facility-cascade-container', 'task-node');

                const protocols = await API.getProtocols();
                const protoSelect = document.getElementById('task-protocol');
                protoSelect.innerHTML = protocols.map(p => `<option value="${p.id}">${this.escapeHTML(this.getLocalizedProtocol(p).name)}</option>`).join('');

                const users = await API.getUsers();
                const assignees = users.filter(u => ['worker', 'supervisor', 'coordinator'].includes(u.role) && u.is_active);
                const workerSelect = document.getElementById('task-worker');
                workerSelect.innerHTML = assignees.map(w => `<option value="${w.id}">${this.escapeHTML(w.name)} (${this.escapeHTML(i18n.t(w.role))})</option>`).join('');

                const supervisors = users.filter(u => ['supervisor', 'coordinator'].includes(u.role) && u.is_active);
                const supSelect = document.getElementById('task-supervisor');
                if (supSelect) {
                    supSelect.innerHTML = supervisors.map(s => `<option value="${s.id}">${this.escapeHTML(s.name)} (${this.escapeHTML(i18n.t(s.role))})</option>`).join('');
                    supSelect.value = this.state.currentUser.id;
                }
            }

            // Render actual task list
            const listContainer = document.getElementById('tasks-list-container');
            const tasks = await API.getTasks();
            this.state.tasks = tasks;

            if (tasks.length === 0) {
                listContainer.innerHTML = `<div style="color:var(--text-secondary);" data-i18n="no_tasks_logged">${this.escapeHTML(i18n.t('no_tasks_logged'))}</div>`;
                return;
            }

            if (role === 'worker') {
                const activeTasks = tasks.filter(t => ['assigned', 'accepted', 'in_progress', 'rejected'].includes(t.status));
                const todayStr = new Date().toDateString();
                const historyTasks = tasks.filter(t => ['completed', 'pending_validation'].includes(t.status) &&
                    new Date(t.end_time || t.created_at).toDateString() === todayStr);

                const renderSingleTask = (t) => {
                    const locProto = this.getLocalizedTaskProtocol(t);
                    let actionButtonsHTML = '';
                    let inlineProtocolHTML = '';
                    if (t.status === 'assigned') {
                        actionButtonsHTML = `
                            <div style="display:flex; gap:8px;">
                                <button class="btn btn-info btn-sm" onclick="App.updateTaskStatus(${t.id}, 'accepted')" data-i18n="btn_accept">Accept</button>
                            </div>
                        `;
                    } else if (t.status === 'accepted') {
                        // Show full protocol inline right after Accept so worker reads it and scrolls down to Start
                        inlineProtocolHTML = this.renderInlineTaskProtocol(t);
                        actionButtonsHTML = `
                            <div style="display:flex; gap:8px; width:100%;">
                                <button class="btn btn-primary" style="width:100%;" onclick="App.openTaskStartModal(${t.id})" data-i18n="btn_start">Start</button>
                            </div>
                        `;
                    } else if (t.status === 'in_progress') {
                        inlineProtocolHTML = this.renderInlineTaskProtocol(t);
                        actionButtonsHTML = `
                            <div style="display:flex; justify-content:flex-end; align-items:center; width:100%; gap:12px; flex-wrap:wrap;">
                                <div class="flex-gap-12">
                                    <button class="btn btn-secondary btn-sm" onclick="App.updateTaskStatus(${t.id}, 'accepted')" data-i18n="btn_pause">Pause</button>
                                    <button class="btn btn-success btn-sm" onclick="App.openTaskCompletionModal(${t.id})" data-i18n="btn_complete">Complete</button>
                                </div>
                            </div>
                        `;
                    } else if (t.status === 'rejected') {
                        actionButtonsHTML = `
                            <div style="display:flex; flex-direction:column; gap:8px; width:100%;">
                                <div class="text-danger" style="font-size:12px; font-weight:500;"><span data-i18n="rejection_reason">Reason</span>: ${this.escapeHTML(t.rejection_reason || '')}</div>
                                <div style="display:flex; gap:8px; justify-content:flex-end;">
                                    <button class="btn btn-info btn-sm" onclick="App.updateTaskStatus(${t.id}, 'accepted')" data-i18n="btn_accept">Accept & Restart</button>
                                </div>
                            </div>
                        `;
                    } else {
                        actionButtonsHTML = `<button class="btn btn-secondary btn-sm" onclick="App.openTaskProtocolModal(${t.id})">${Icons.protocols(14)} <span data-i18n="view_protocol">View Protocol</span></button>`;
                    }

                    const locationImageHTML = t.photo_location ? `
                        <div style="margin-top:12px; display:flex; flex-direction:column; gap:6px;">
                            <span class="task-meta-item" style="font-size:12px; color:var(--text-secondary);">${Icons.mapPin(13)} <span data-i18n="place_to_clean">Place to clean</span></span>
                            <div style="position:relative; width:120px; height:80px; border-radius:6px; overflow:hidden; border:1px solid var(--border-color); background: var(--bg-deep); cursor:pointer;" onclick="App.showImageZoomModal('/static/uploads/${this.escapeHTML(t.photo_location)}')">
                                <img src="/static/uploads/${this.escapeHTML(t.photo_location)}" loading="lazy" decoding="async" style="width:100%; height:100%; object-fit:cover;">
                            </div>
                        </div>
                    ` : '';

                    return `
                        <div class="task-card">
                            <div class="flex-between">
                                <div style="display:flex; align-items:center; gap:8px; min-width:0;">
                                    <span class="shift-stamp" style="font-size:12px; color:var(--text-muted);">#${t.id}</span>
                                    <h4 style="font-size:15px; font-weight:500;"><bdi>${this.escapeHTML(locProto.name)}</bdi></h4>
                                </div>
                                <span class="status-badge badge-${this.escapeHTML(t.status)}">${this.escapeHTML(i18n.t(`task_status_${t.status}`))}</span>
                            </div>
                            <div class="task-meta-item" style="font-size:13px; color:var(--text-secondary); margin-top:8px;">
                                ${Icons.mapPin(14)} <span><bdi>${this.escapeHTML(t.node_name)}</bdi></span>
                            </div>
                            
                            <div class="task-meta-row">
                                ${t.worker_name ? `<div class="task-meta-item">${Icons.user(13)} <bdi>${this.escapeHTML(t.worker_name)}</bdi></div>` : ''}
                                ${t.supervisor_name ? `<div class="task-meta-item">${Icons.tasks(13)} <bdi>${this.escapeHTML(t.supervisor_name)}</bdi></div>` : ''}
                                <div class="task-meta-item mono-num">${Icons.calendar(13)} ${this.escapeHTML(new Date(t.created_at).toLocaleDateString(i18n.currentLang))}</div>
                            </div>
                            
                            ${locationImageHTML}
                            ${inlineProtocolHTML}
                            
                            ${t.consumptions && t.consumptions.length > 0 ? `
                                <div style="margin-top:12px; font-size:12px;">
                                    <span style="font-weight:700;" data-i18n="consumed_products">Consumed products</span>:
                                    <span style="color:var(--text-secondary);">${t.consumptions.map(c => ` ${this.escapeHTML(c.item_name)} (${c.quantity_used} ${this.escapeHTML(c.unit)})`).join(',')}</span>
                                </div>
                            ` : ''}
                            
                            <div style="display:flex; justify-content:flex-end; flex-wrap:wrap; gap:6px; margin-top:16px;">
                                ${actionButtonsHTML}
                            </div>
                        </div>
                    `;
                };

                const activeTasksHTML = activeTasks.length > 0
                    ? activeTasks.map(renderSingleTask).join('')
                    : `<div style="color:var(--text-secondary); font-size:14px; padding:12px 0;" data-i18n="no_active_tasks">${this.escapeHTML(i18n.t('no_active_tasks'))}</div>`;

                const historyTasksHTML = historyTasks.length > 0
                    ? historyTasks.map(renderSingleTask).join('')
                    : `<div style="color:var(--text-secondary); font-size:14px; padding:12px 0;" data-i18n="no_history_today">${this.escapeHTML(i18n.t('no_history_today'))}</div>`;

                listContainer.innerHTML = `
                    <h4 style="font-size:16px; font-weight:700; color:var(--text-primary); margin-bottom:8px;" data-i18n="active_tasks_header">Active Tasks</h4>
                    <div style="display:flex; flex-direction:column; gap:16px; margin-bottom:24px;">
                        ${activeTasksHTML}
                    </div>
                    <hr style="border:0; border-top:1px solid var(--border-color); margin-bottom:24px;">
                    <h4 style="font-size:16px; font-weight:700; color:var(--text-primary); margin-bottom:8px;" data-i18n="history_today_header">History of the Day</h4>
                    <div style="display:flex; flex-direction:column; gap:16px;">
                        ${historyTasksHTML}
                    </div>
                `;
            } else {
                listContainer.innerHTML = tasks.map(t => {
                    const locProto = this.getLocalizedTaskProtocol(t);
                    let actionButtonsHTML = '';
                    let inlineProtocolHTML = '';

                    // If this task is assigned to the current supervisor/coordinator to execute, show inline protocol after Accept + execution controls
                    if (t.worker_id === this.state.currentUser.id) {
                        if (t.status === 'assigned') {
                            actionButtonsHTML += `<button class="btn btn-info btn-sm" onclick="App.updateTaskStatus(${t.id}, 'accepted')" data-i18n="btn_accept">Accept</button>`;
                        } else if (t.status === 'accepted') {
                            inlineProtocolHTML = this.renderInlineTaskProtocol(t);
                            actionButtonsHTML += `<button class="btn btn-primary btn-sm" onclick="App.openTaskStartModal(${t.id})" data-i18n="btn_start">Start</button>`;
                        } else if (t.status === 'in_progress') {
                            inlineProtocolHTML = this.renderInlineTaskProtocol(t);
                            actionButtonsHTML += `<button class="btn btn-secondary btn-sm" onclick="App.updateTaskStatus(${t.id}, 'accepted')" data-i18n="btn_pause">Pause</button> `;
                            actionButtonsHTML += `<button class="btn btn-success btn-sm" onclick="App.openTaskCompletionModal(${t.id})" data-i18n="btn_complete">Complete</button>`;
                        } else if (t.status === 'rejected') {
                            actionButtonsHTML += `<button class="btn btn-info btn-sm" onclick="App.updateTaskStatus(${t.id}, 'accepted')" data-i18n="btn_accept">Accept</button>`;
                        }
                    }

                    if ((role === 'validator' || role === 'coordinator' || role === 'supervisor') && t.status === 'pending_validation') {
                        const space = actionButtonsHTML ? ' ' : '';
                        actionButtonsHTML += `${space}<button class="btn btn-success" style="padding:6px 12px; font-size:12px;" onclick="App.openTaskValidationModal(${t.id})" data-i18n="btn_audit_validation">Audit Validation</button>`;
                    }

                    if ((role === 'coordinator' || role === 'supervisor') && ['completed', 'pending_validation', 'rejected'].includes(t.status)) {
                        const space = actionButtonsHTML ? ' ' : '';
                        actionButtonsHTML += `${space}<button class="btn btn-secondary" style="padding:6px 12px; font-size:12px;" onclick="App.openTaskDetailsModal(${t.id})" data-i18n="view_details">View Details</button>`;
                    }

                    // Add Edit and Delete buttons for supervisor/coordinator
                    if (role === 'coordinator' || role === 'supervisor') {
                        const space = actionButtonsHTML ? ' ' : '';
                        actionButtonsHTML += `${space}<button class="btn btn-secondary btn-sm" onclick="App.openEditTaskModal(${t.id})">${Icons.edit(13)} <span data-i18n="btn_edit">Edit</span></button>`;
                        actionButtonsHTML += ` <button class="btn btn-danger btn-sm" onclick="App.handleDeleteTask(${t.id})">${Icons.trash(13)} <span data-i18n="btn_delete">Delete</span></button>`;
                    }

                    const locationImageHTML = t.photo_location ? `
                        <div style="margin-top:12px; display:flex; flex-direction:column; gap:6px;">
                            <span class="task-meta-item" style="font-size:12px; color:var(--text-secondary);">${Icons.mapPin(13)} <span data-i18n="place_to_clean">Place to clean</span></span>
                            <div style="position:relative; width:120px; height:80px; border-radius:6px; overflow:hidden; border:1px solid var(--border-color); background: var(--bg-deep); cursor:pointer;" onclick="App.showImageZoomModal('/static/uploads/${this.escapeHTML(t.photo_location)}')">
                                <img src="/static/uploads/${this.escapeHTML(t.photo_location)}" loading="lazy" decoding="async" style="width:100%; height:100%; object-fit:cover;">
                            </div>
                        </div>
                    ` : '';

                    return `
                        <div class="task-card">
                            <div class="flex-between">
                                <div style="display:flex; align-items:center; gap:8px; min-width:0;">
                                    <span class="shift-stamp" style="font-size:12px; color:var(--text-muted);">#${t.id}</span>
                                    <h4 style="font-size:15px; font-weight:500;"><bdi>${this.escapeHTML(locProto.name)}</bdi></h4>
                                </div>
                                <span class="status-badge badge-${this.escapeHTML(t.status)}">${this.escapeHTML(i18n.t(`task_status_${t.status}`))}</span>
                            </div>
                            <div class="task-meta-item" style="font-size:13px; color:var(--text-secondary); margin-top:8px;">
                                ${Icons.mapPin(14)} <span><bdi>${this.escapeHTML(t.node_name)}</bdi></span>
                            </div>
                            
                            <div class="task-meta-row">
                                ${t.worker_name ? `<div class="task-meta-item">${Icons.user(13)} <bdi>${this.escapeHTML(t.worker_name)}</bdi></div>` : ''}
                                ${t.supervisor_name ? `<div class="task-meta-item">${Icons.tasks(13)} <bdi>${this.escapeHTML(t.supervisor_name)}</bdi></div>` : ''}
                                <div class="task-meta-item mono-num">${Icons.calendar(13)} ${this.escapeHTML(new Date(t.created_at).toLocaleDateString(i18n.currentLang))}</div>
                            </div>
                            
                            ${locationImageHTML}
                            ${inlineProtocolHTML}
                            
                            ${t.consumptions && t.consumptions.length > 0 ? `
                                <div style="margin-top:12px; font-size:12px;">
                                    <span style="font-weight:700;" data-i18n="consumed_products">Consumed products</span>:
                                    <span style="color:var(--text-secondary);">${t.consumptions.map(c => ` ${this.escapeHTML(c.item_name)} (${c.quantity_used} ${this.escapeHTML(c.unit)})`).join(',')}</span>
                                </div>
                            ` : ''}
                            
                            <div style="display:flex; justify-content:flex-end; flex-wrap:wrap; gap:6px; margin-top:16px;">
                                ${actionButtonsHTML}
                            </div>
                        </div>
                    `;
                }).join('');
            }

            i18n.translateDOM();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleCreateTask(e) {
        e.preventDefault();
        const node_id = document.getElementById('task-node').value;
        const protocol_id = document.getElementById('task-protocol').value;
        const worker_id = document.getElementById('task-worker').value;
        const supervisor_id = document.getElementById('task-supervisor')?.value || this.state.currentUser.id;
        const photo_location = document.getElementById('task-location-data') ? document.getElementById('task-location-data').value : '';

        try {
            await API.createTask({ node_id, protocol_id, worker_id, supervisor_id, photo_location });
            this.showToast(i18n.t('toast_task_created'));
            const panel = document.getElementById('add-task-panel');
            if (panel) {
                const form = panel.querySelector('form');
                if (form) form.reset();

                // Reset location photo uploader fields
                const preview = document.getElementById('task-location-preview');
                if (preview) {
                    preview.style.display = 'none';
                    preview.src = '';
                }
                const dataField = document.getElementById('task-location-data');
                if (dataField) dataField.value = '';
            }
            this.toggleAddTaskPanel();
            this.loadTasksViewDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async updateTaskStatus(taskId, status) {
        try {
            await API.updateTaskStatus(taskId, status);
            this.showToast(`${i18n.t('toast_task_status_updated')}: ${i18n.t(`task_status_${status}`)}`);
            this.loadTasksViewDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    openTaskProtocolModal(taskId) {
        const task = this.state.tasks.find(t => t.id === taskId);
        if (!task) return;

        const lp = this.getLocalizedTaskProtocol(task);
        document.getElementById('proto-modal-name').textContent = lp.name;
        document.getElementById('proto-modal-desc').textContent = lp.description || i18n.t('no_description');
        document.getElementById('proto-modal-duration').textContent = `${task.protocol_duration || 0} ${i18n.t('min_label')}`;

        // Render steps
        const stepsContainer = document.getElementById('proto-modal-steps');
        if (lp.steps && lp.steps.length > 0) {
            stepsContainer.innerHTML = `<ol style="padding-inline-start: 20px; display: flex; flex-direction: column; gap: 8px; margin: 0;">` +
                lp.steps.map(step => `
                    <li style="color: var(--text-primary); font-size: 14px;">
                        ${this.escapeHTML(step)}
                    </li>
                `).join('') + `</ol>`;
        } else {
            stepsContainer.innerHTML = `<div style="color: var(--text-muted); font-style: italic;">${this.escapeHTML(i18n.t('no_steps_defined'))}</div>`;
        }

        // Render requirements
        const reqsContainer = document.getElementById('proto-modal-requirements');
        if (task.protocol_requirements && task.protocol_requirements.length > 0) {
            reqsContainer.innerHTML = `<ul style="padding-inline-start: 20px; display: flex; flex-direction: column; gap: 6px; margin: 0;">` +
                task.protocol_requirements.map(req => `
                    <li>
                        ${this.escapeHTML(req.item_name)}: <b style="color:var(--text-primary);">${req.quantity_required} ${this.escapeHTML(req.unit)}</b>
                    </li>
                `).join('') + `</ul>`;
        } else {
            reqsContainer.innerHTML = `<div style="color: var(--text-muted); font-style: italic;">${this.escapeHTML(i18n.t('no_materials_required'))}</div>`;
        }

        document.getElementById('task-protocol-details-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    async openEditTaskModal(taskId) {
        const task = this.state.tasks.find(t => t.id === taskId);
        if (!task) return;

        document.getElementById('edit-task-id').value = task.id;

        // Populate facility & node selector list
        const nodes = await API.getFacilityHierarchy();
        this.state.facilityNodes = nodes;
        
        this.renderFacilityCascade('edit-task-facility-cascade-container', 'edit-task-node', task.node_id);

        // Populate protocol selector list
        const protocols = await API.getProtocols();
        const protoSelect = document.getElementById('edit-task-protocol');
        protoSelect.innerHTML = protocols.map(p => `<option value="${p.id}">${this.escapeHTML(this.getLocalizedProtocol(p).name)}</option>`).join('');
        protoSelect.value = task.protocol_id;

        // Populate assignee (worker / supervisor / coordinator) and supervisor selectors
        const users = await API.getUsers();
        const assignees = users.filter(u => ['worker', 'supervisor', 'coordinator'].includes(u.role) && u.is_active);
        const workerSelect = document.getElementById('edit-task-worker');
        workerSelect.innerHTML = assignees.map(w => `<option value="${w.id}">${this.escapeHTML(w.name)} (${this.escapeHTML(i18n.t(w.role))})</option>`).join('');
        workerSelect.value = task.worker_id;

        const supervisors = users.filter(u => ['supervisor', 'coordinator'].includes(u.role) && u.is_active);
        const supSelect = document.getElementById('edit-task-supervisor');
        if (supSelect) {
            supSelect.innerHTML = supervisors.map(s => `<option value="${s.id}">${this.escapeHTML(s.name)} (${this.escapeHTML(i18n.t(s.role))})</option>`).join('');
            supSelect.value = task.supervisor_id || this.state.currentUser.id;
        }

        // Populate status
        document.getElementById('edit-task-status').value = task.status;

        // Reset image uploaders
        document.getElementById('edit-location-preview').style.display = 'none';
        document.getElementById('edit-location-preview').src = '';
        document.getElementById('edit-task-location-data').value = '';

        const existingImg = document.getElementById('edit-location-preview-existing');
        if (task.photo_location) {
            existingImg.src = `/static/uploads/${task.photo_location}`;
            existingImg.style.display = 'block';
            document.getElementById('edit-task-location-data').value = task.photo_location;
        } else {
            existingImg.style.display = 'none';
            existingImg.src = '';
        }

        document.getElementById('edit-task-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    closeEditTaskModal() {
        document.getElementById('edit-task-modal').style.display = 'none';
    },

    async handleSubmitEditTask(e) {
        e.preventDefault();
        const taskId = document.getElementById('edit-task-id').value;
        const node_id = document.getElementById('edit-task-node').value;
        const protocol_id = document.getElementById('edit-task-protocol').value;
        const worker_id = document.getElementById('edit-task-worker').value;
        const supervisor_id = document.getElementById('edit-task-supervisor')?.value;
        const status = document.getElementById('edit-task-status').value;
        const photo_location = document.getElementById('edit-task-location-data').value;

        try {
            await API.updateTask(taskId, { node_id, protocol_id, worker_id, supervisor_id, status, photo_location });
            this.showToast(i18n.t('toast_task_updated'));
            this.closeEditTaskModal();
            this.loadTasksViewDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleDeleteTask(taskId) {
        if (!confirm(i18n.t('confirm_delete_task'))) return;
        try {
            await API.deleteTask(taskId);
            this.showToast(i18n.t('toast_task_deleted'));
            this.loadTasksViewDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    showImageZoomModal(imgUrl) {
        const modal = document.getElementById('image-zoom-modal');
        const img = document.getElementById('zoom-modal-img');
        if (modal && img) {
            img.src = imgUrl;
            modal.style.display = 'flex';
        }
    },

    openTaskStartModal(taskId) {
        document.getElementById('start-task-id').value = taskId;
        document.getElementById('preview-before-start').style.display = 'none';
        document.getElementById('preview-before-start').src = '';
        document.getElementById('data-before-start').value = '';
        document.getElementById('task-start-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    closeTaskStartModal() {
        document.getElementById('task-start-modal').style.display = 'none';
    },

    async handleSubmitTaskStart(e) {
        e.preventDefault();
        const id = document.getElementById('start-task-id').value;
        const photo_before = document.getElementById('data-before-start').value;
        if (!photo_before) {
            this.showToast(i18n.t('toast_before_photo_required'), "error");
            return;
        }
        try {
            await API.updateTaskStatus(id, 'in_progress', { photo_before });
            this.showToast(i18n.t('toast_task_started'));
            this.closeTaskStartModal();
            this.loadTasksViewDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    // --- Worker Completion Panel ---
    async openTaskCompletionModal(taskId) {
        const task = this.state.tasks.find(t => t.id === taskId);
        if (!task) return;

        document.getElementById('complete-task-id').value = task.id;
        document.getElementById('complete-task-notes').value = '';

        // Set photo before preview
        const completionPreviewBefore = document.getElementById('completion-preview-before');
        if (completionPreviewBefore) {
            completionPreviewBefore.src = task.photo_before ? `/static/uploads/${task.photo_before}` : '';
        }

        // Reset photo previews
        document.getElementById('preview-after').style.display = 'none';
        document.getElementById('data-after').value = '';

        // Clear additional consumptions
        const addConsContainer = document.getElementById('additional-consumptions');
        if (addConsContainer) {
            addConsContainer.innerHTML = '';
        }

        // Fetch inventory if empty
        if (this.state.inventoryItems.length === 0) {
            try {
                this.state.inventoryItems = await API.getInventory();
            } catch (err) {
                console.error("Failed to load inventory items", err);
            }
        }

        // Load localized steps as checklist compliance directly from the task's protocol data
        const stepsContainer = document.getElementById('complete-task-steps');
        const locProto = this.getLocalizedTaskProtocol(task);
        const protocol = this.state.protocols.find(p => p.id === task.protocol_id || p.name === task.protocol_name);

        if (locProto.steps && locProto.steps.length > 0) {
            stepsContainer.innerHTML = locProto.steps.map((step, idx) => `
                <div class="step-checklist-item" onclick="App.toggleChecklistStep(this, event)">
                    <input type="checkbox" class="step-checklist-checkbox" id="step-chk-${idx}" required>
                    <span id="step-lbl-${idx}">${this.escapeHTML(step)}</span>
                </div>
            `).join('');
        } else {
            stepsContainer.innerHTML = this.escapeHTML(i18n.t('none_label'));
        }

        // Load consumption auto-fills based on protocol requirements
        const consContainer = document.getElementById('complete-task-consumptions');
        const reqs = (protocol && protocol.requirements && protocol.requirements.length)
            ? protocol.requirements
            : (task.protocol_requirements || []);
        if (reqs.length > 0) {
            consContainer.innerHTML = reqs.map(r => `
                <div class="flex-gap-12">
                    <span style="flex:2; font-size:14px; font-weight:500;">${this.escapeHTML(r.item_name)} (${this.escapeHTML(r.unit)})</span>
                    <input type="number" step="0.1" class="form-control completion-cons-qty-req" style="flex:1;" 
                        data-item-id="${this.escapeHTML(r.item_id)}" data-name="${this.escapeHTML(r.item_name)}" data-unit="${this.escapeHTML(r.unit)}"
                        value="${this.escapeHTML(r.quantity_required)}" placeholder="${this.escapeHTML(i18n.t('qty_placeholder'))}" required>
                </div>
            `).join('');
        } else {
            consContainer.innerHTML = this.escapeHTML(i18n.t('no_materials_required'));
        }

        // Start live elapsed timer in modal
        this.startActiveWorkerTimerDisplay(task.start_time);

        document.getElementById('task-completion-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    closeTaskCompletionModal() {
        document.getElementById('task-completion-modal').style.display = 'none';
        this.stopActiveWorkerTimerDisplay();
    },

    addConsumptionRow(itemId = '', qty = '') {
        const container = document.getElementById('additional-consumptions');
        if (!container) return;

        const rowId = `add-cons-row-${Date.now()}-${Math.floor(Math.random() * 10000)}`;
        const row = document.createElement('div');
        row.className = 'flex-gap-12';
        row.id = rowId;
        row.style.alignItems = 'center';

        const optionsHTML = this.state.inventoryItems.map(item => `
            <option value="${item.id}" ${item.id == itemId ? 'selected' : ''}>${this.escapeHTML(item.name)} (${this.escapeHTML(item.unit)})</option>
        `).join('');

        row.innerHTML = `
            <select class="form-control completion-cons-item" style="flex:2;" required>
                <option value="" disabled ${!itemId ? 'selected' : ''} data-i18n="select_product">Select Product...</option>
                ${optionsHTML}
            </select>
            <input type="number" step="0.1" class="form-control completion-cons-qty-add" style="flex:1;" 
                placeholder="${this.escapeHTML(i18n.t('qty_placeholder'))}" value="${this.escapeHTML(qty)}" required>
            <button type="button" class="btn btn-danger" onclick="document.getElementById('${rowId}').remove()" style="padding:6px 12px; font-weight:bold;">&times;</button>
        `;

        container.appendChild(row);
        i18n.translateDOM();
    },

    toggleChecklistStep(div, ev) {
        const chk = div.querySelector('input[type="checkbox"]');
        const lbl = div.querySelector('span');
        if (chk && lbl) {
            // toggle only if click didn't land directly on checkbox (avoid double click)
            if (!ev || ev.target !== chk) {
                chk.checked = !chk.checked;
            }
            if (chk.checked) {
                lbl.className = 'step-text-completed';
            } else {
                lbl.className = '';
            }
        }
    },

    startActiveWorkerTimerDisplay(startTimeStr) {
        this.stopActiveWorkerTimerDisplay();

        const start = startTimeStr ? new Date(startTimeStr) : new Date();
        const display = document.getElementById('modal-timer-text');

        const updateTimer = () => {
            const diffMs = new Date() - start;
            const diffSecs = Math.floor(diffMs / 1000);

            const hours = String(Math.floor(diffSecs / 3600)).padStart(2, '0');
            const mins = String(Math.floor((diffSecs % 3600) / 60)).padStart(2, '0');
            const secs = String(diffSecs % 60).padStart(2, '0');

            if (display) {
                display.textContent = `${hours}:${mins}:${secs}`;
            }
        };

        updateTimer();
        this.state.activeTimerInterval = setInterval(updateTimer, 1000);
    },

    stopActiveWorkerTimerDisplay() {
        if (this.state.activeTimerInterval) {
            clearInterval(this.state.activeTimerInterval);
            this.state.activeTimerInterval = null;
        }
    },

    handlePhotoUpload(input, imgElementId, dataFieldId) {
        const file = input.files[0];
        if (!file) return;

        const applyResult = (dataUrl) => {
            const imgEl = document.getElementById(imgElementId);
            const dataEl = document.getElementById(dataFieldId);
            if (imgEl) {
                imgEl.src = dataUrl;
                imgEl.style.display = 'block';
            }
            if (dataEl) dataEl.value = dataUrl;
        };

        const reader = new FileReader();
        reader.onload = (e) => {
            const rawUrl = e.target.result;
            const img = new Image();
            img.onload = () => {
                try {
                    const maxDim = 1280;
                    let w = img.naturalWidth || img.width;
                    let h = img.naturalHeight || img.height;
                    if (w > maxDim || h > maxDim) {
                        const scale = Math.min(maxDim / w, maxDim / h);
                        w = Math.max(1, Math.round(w * scale));
                        h = Math.max(1, Math.round(h * scale));
                    }
                    const canvas = document.createElement('canvas');
                    canvas.width = w;
                    canvas.height = h;
                    const ctx = canvas.getContext('2d');
                    ctx.drawImage(img, 0, 0, w, h);
                    let compressed = canvas.toDataURL('image/webp', 0.78);
                    if (!compressed.startsWith('data:image/webp')) {
                        compressed = canvas.toDataURL('image/jpeg', 0.8);
                    }
                    applyResult(compressed.length < rawUrl.length ? compressed : rawUrl);
                } catch (_) {
                    applyResult(rawUrl);
                }
            };
            img.onerror = () => applyResult(rawUrl);
            img.src = rawUrl;
        };
        reader.readAsDataURL(file);
    },

    async handleSubmitTaskCompletion(e) {
        e.preventDefault();
        const id = document.getElementById('complete-task-id').value;
        const notes = document.getElementById('complete-task-notes').value;
        const photo_after = document.getElementById('data-after').value;

        if (!photo_after) {
            this.showToast(i18n.t('toast_after_photo_required'), "error");
            return;
        }

        // Grab values from consumption fields
        const consumptions = [];

        // 1. Required consumptions
        document.querySelectorAll('.completion-cons-qty-req').forEach(input => {
            const item_id = input.getAttribute('data-item-id');
            const quantity = parseFloat(input.value);
            if (item_id && !isNaN(quantity) && quantity >= 0) {
                consumptions.push({ item_id, quantity });
            }
        });

        // 2. Added/Additional consumptions
        document.querySelectorAll('[id^="add-cons-row-"]').forEach(row => {
            const select = row.querySelector('.completion-cons-item');
            const input = row.querySelector('.completion-cons-qty-add');
            if (select && input) {
                const item_id = select.value;
                const quantity = parseFloat(input.value);
                if (item_id && !isNaN(quantity) && quantity >= 0) {
                    consumptions.push({ item_id, quantity });
                }
            }
        });

        try {
            await API.submitTaskValidation(id, { notes, consumptions, photo_after });
            this.showToast(i18n.t('toast_task_submitted'));
            this.closeTaskCompletionModal();
            this.loadTasksViewDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    // --- Validator Panel ---
    openTaskValidationModal(taskId) {
        const task = this.state.tasks.find(t => t.id === taskId);
        if (!task) return;

        document.getElementById('validate-task-id').value = task.id;
        document.getElementById('validate-worker-notes').textContent = task.notes || i18n.t('none_label');
        document.getElementById('validate-reject-reason').value = '';

        // Load photos
        document.getElementById('validate-preview-before').src = task.photo_before ? `/static/uploads/${task.photo_before}` : '';
        document.getElementById('validate-preview-after').src = task.photo_after ? `/static/uploads/${task.photo_after}` : '';

        // Load consumed materials
        const consList = document.getElementById('validate-consumptions-list');
        if (task.consumptions && task.consumptions.length > 0) {
            consList.innerHTML = task.consumptions.map(c => `<div class="consumption-row"><span>${this.escapeHTML(c.item_name)}</span><span class="mono-num">${this.escapeHTML(c.quantity_used)} ${this.escapeHTML(c.unit)}</span></div>`).join('');
        } else {
            consList.innerHTML = this.escapeHTML(i18n.t('none_label'));
        }

        // Reset rejection layout
        document.getElementById('rejection-reason-container').style.display = 'none';
        document.getElementById('btn-show-reject').style.display = 'inline-flex';
        document.getElementById('btn-submit-reject').style.display = 'none';

        document.getElementById('task-validation-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    openTaskDetailsModal(taskId) {
        const task = this.state.tasks.find(t => t.id === taskId);
        if (!task) return;

        document.getElementById('details-worker-notes').textContent = task.notes || i18n.t('none_label');

        // Load photos
        document.getElementById('details-preview-before').src = task.photo_before ? `/static/uploads/${task.photo_before}` : '';
        document.getElementById('details-preview-after').src = task.photo_after ? `/static/uploads/${task.photo_after}` : '';

        // Load consumed materials
        const consList = document.getElementById('details-consumptions-list');
        if (task.consumptions && task.consumptions.length > 0) {
            consList.innerHTML = task.consumptions.map(c => `<div class="consumption-row"><span>${this.escapeHTML(c.item_name)}</span><span class="mono-num">${this.escapeHTML(c.quantity_used)} ${this.escapeHTML(c.unit)}</span></div>`).join('');
        } else {
            consList.innerHTML = this.escapeHTML(i18n.t('none_label'));
        }

        // Load rejection reason if active
        const rejectContainer = document.getElementById('details-rejection-container');
        if (task.status === 'rejected' && task.rejection_reason) {
            rejectContainer.style.display = 'block';
            document.getElementById('details-reject-reason').textContent = task.rejection_reason;
        } else {
            rejectContainer.style.display = 'none';
        }

        document.getElementById('task-details-modal').style.display = 'flex';
        i18n.translateDOM();
    },

    async submitTaskValidationDecision(approved) {
        const id = document.getElementById('validate-task-id').value;
        const reason = document.getElementById('validate-reject-reason').value;

        if (!approved && !reason) {
            this.showToast(i18n.t('toast_rejection_reason_required'), "error");
            return;
        }

        try {
            await API.validateTask(id, approved, reason);
            this.showToast(approved ? i18n.t('toast_task_approved') : i18n.t('toast_task_rejected'));
            document.getElementById('task-validation-modal').style.display = 'none';
            this.loadTasksViewDataAndRender();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    // --- 7. Audit Trail View (Coordinator Only) ---
    async renderAuditView() {
        const container = document.getElementById('view-content');
        container.innerHTML = `
            <div class="glass-panel">
                <h3 data-i18n="audit_trail_title">System Audit Log</h3>
                
                <!-- Filters Bar -->
                <div class="flex-gap-12 mb-24 mt-24" style="flex-wrap: wrap; align-items: flex-end;">
                    <div class="form-group" style="margin:0; min-width:150px;">
                        <label style="font-size:12px; margin-bottom:4px; display:block;" data-i18n="start_date">Start Date</label>
                        <input type="date" id="audit-start-date" class="form-control" style="padding: 6px 12px; height: 38px;">
                    </div>
                    <div class="form-group" style="margin:0; min-width:150px;">
                        <label style="font-size:12px; margin-bottom:4px; display:block;" data-i18n="end_date">End Date</label>
                        <input type="date" id="audit-end-date" class="form-control" style="padding: 6px 12px; height: 38px;">
                    </div>
                    <div class="form-group" style="margin:0; min-width:150px;">
                        <label style="font-size:12px; margin-bottom:4px; display:block;" data-i18n="actor_label">Actor</label>
                        <select id="audit-user-select" class="form-control" style="padding: 6px 12px; height: 38px;">
                            <option value="" data-i18n="all_users">All Users</option>
                        </select>
                    </div>
                    <button class="btn btn-primary" onclick="App.applyAuditFilters()" style="padding: 0 16px; height: 38px;" data-i18n="btn_filter">Filter</button>
                    <button class="btn btn-secondary" onclick="App.resetAuditFilters()" style="padding: 0 16px; height: 38px;" data-i18n="btn_reset">Reset</button>
                    <button class="btn btn-secondary" onclick="App.exportAuditToExcel()" style="padding: 0 16px; height: 38px;" data-i18n="btn_export_audit">Export Audit Trail</button>
                </div>

                <div class="table-container">
                    <table id="audit-table">
                        <thead>
                            <tr>
                                <th data-i18n="audit_user">Actor</th>
                                <th data-i18n="type">Role</th>
                                <th data-i18n="audit_action">Action</th>
                                <th data-i18n="audit_details">Details</th>
                                <th data-i18n="created_at">Timestamp</th>
                            </tr>
                        </thead>
                        <tbody>
                            <tr><td colspan="5" data-i18n="loading">Loading...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>
        `;

        // Fetch users to populate selector
        try {
            const users = await API.getUsers();
            const select = document.getElementById('audit-user-select');
            if (select) {
                const usernames = [...new Set(users.map(u => u.username))];
                select.innerHTML = `<option value="" data-i18n="all_users">${this.escapeHTML(i18n.t('all_users'))}</option>` +
                    usernames.map(username => `<option value="${this.escapeHTML(username)}">${this.escapeHTML(username)}</option>`).join('');
            }
        } catch (err) {
            console.error("Failed to load users for filter", err);
        }

        await this.loadAuditLogsAndRender();
        i18n.translateDOM();
    },

    async loadAuditLogsAndRender(filters = {}) {
        try {
            const logs = await API.getAuditLogs(filters);
            const tbody = document.querySelector('#audit-table tbody');
            if (tbody) {
                if (logs.length === 0) {
                    tbody.innerHTML = `<tr><td colspan="5" style="text-align:center; color:var(--text-secondary);" data-i18n="no_logs_found">${this.escapeHTML(i18n.t('no_logs_found'))}</td></tr>`;
                } else {
                    tbody.innerHTML = logs.map(l => `
                        <tr>
                            <td data-label="${this.escapeHTML(i18n.t('audit_user'))}"><b><bdi dir="ltr">${this.escapeHTML(l.username)}</bdi></b></td>
                            <td data-label="${this.escapeHTML(i18n.t('type'))}"><span class="user-role-${this.escapeHTML(l.role)}">${this.escapeHTML(i18n.t(l.role))}</span></td>
                            <td data-label="${this.escapeHTML(i18n.t('audit_action'))}"><code dir="ltr" style="color:var(--info); font-weight:700;">${this.escapeHTML(l.action)}</code></td>
                            <td data-label="${this.escapeHTML(i18n.t('audit_details'))}"><span style="font-size:13px; color:var(--text-secondary);"><bdi>${this.escapeHTML(l.details || '')}</bdi></span></td>
                            <td data-label="${this.escapeHTML(i18n.t('created_at'))}" class="mono-num">${this.escapeHTML(new Date(l.created_at).toLocaleString(i18n.currentLang))}</td>
                        </tr>
                    `).join('');
                }
            }
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    applyAuditFilters() {
        const start_date = document.getElementById('audit-start-date').value;
        const end_date = document.getElementById('audit-end-date').value;
        const username = document.getElementById('audit-user-select').value;

        const filters = {};
        if (start_date) filters.start_date = start_date;
        if (end_date) filters.end_date = end_date;
        if (username) filters.username = username;

        this.loadAuditLogsAndRender(filters);
    },

    resetAuditFilters() {
        document.getElementById('audit-start-date').value = '';
        document.getElementById('audit-end-date').value = '';
        document.getElementById('audit-user-select').value = '';
        this.loadAuditLogsAndRender();
    },

    // --- 8. Reports & Backup Settings View ---
    async renderReportsView() {
        const container = document.getElementById('view-content');
        const role = this.state.currentUser.role;

        let backupSettingsHTML = '';
        if (role === 'coordinator') {
            backupSettingsHTML = `
                <div class="glass-panel mt-24">
                    <h3 data-i18n="backup_title">System Administration & Backup</h3>
                    <p data-i18n="backup_desc" style="color:var(--text-secondary); margin-top:8px; font-size:13px;">Trigger manual database snapshots locally. Automated backups run every 24 hours.</p>
                    <div class="mt-24">
                        <button class="btn btn-primary" onclick="App.triggerManualBackup()" data-i18n="btn_backup_now">Backup SQLite Database Now</button>
                    </div>
                </div>
            `;
        }

        container.innerHTML = `
            <!-- Reports Filters Inline Toolbar -->
            <div class="glass-panel mb-24" style="display:flex; justify-content:space-between; align-items:center; flex-wrap:wrap; gap:16px; padding:12px 20px;">
                <div style="display:flex; align-items:center; gap:16px; flex-wrap:wrap; flex:1;">
                    <div style="display:flex; align-items:center; gap:8px;">
                        <label style="font-size:13px; color:var(--text-secondary); white-space:nowrap; margin:0;" data-i18n="start_date">Start Date</label>
                        <input type="date" id="rep-start-date" class="form-control" style="width:auto; margin:0;">
                    </div>
                    <div style="display:flex; align-items:center; gap:8px;">
                        <label style="font-size:13px; color:var(--text-secondary); white-space:nowrap; margin:0;" data-i18n="end_date">End Date</label>
                        <input type="date" id="rep-end-date" class="form-control" style="width:auto; margin:0;">
                    </div>
                    <div style="display:flex; gap:8px;">
                        <button class="btn btn-primary btn-sm" onclick="App.applyReportsFilters()" data-i18n="btn_filter">Filter</button>
                        <button class="btn btn-secondary btn-sm" onclick="App.resetReportsFilters()" data-i18n="btn_reset">Reset</button>
                    </div>
                </div>
                <button class="btn btn-secondary btn-sm" onclick="App.exportReportsToExcel()">
                    ${Icons.download(15)} <span data-i18n="btn_export_excel">Export to Excel</span>
                </button>
            </div>

            <!-- KPI Summary Row (Numbers Only, Tabular Mono) -->
            <div class="reports-kpi-row">
                <div class="kpi-card">
                    <span class="kpi-label" data-i18n="kpi_avg_duration">Avg Clean Duration</span>
                    <span id="kpi-avg-duration" class="kpi-value">—</span>
                </div>
                <div class="kpi-card">
                    <span class="kpi-label" data-i18n="kpi_pass_rate">Validation Pass Rate</span>
                    <span id="kpi-pass-rate" class="kpi-value accent">—</span>
                </div>
                <div class="kpi-card">
                    <span class="kpi-label" data-i18n="kpi_completed_tasks">Completed Tasks</span>
                    <span id="kpi-completed-tasks" class="kpi-value">—</span>
                </div>
            </div>

            <!-- Asymmetric Reports Moment: 2fr Primary Chart + 1fr Compact Ranked List -->
            <div class="reports-primary-grid">
                <div class="glass-panel">
                    <h3 data-i18n="rep_machine_clean_time">Average Clean Times by Machine</h3>
                    <p style="font-size:13px; color:var(--text-secondary); margin-top:4px; margin-bottom:12px;" data-i18n="rep_machine_clean_time_desc">Comparison of sanitation cycle durations.</p>
                    <div style="font-size:12px; color:var(--text-muted); margin-bottom:4px;" data-i18n="metric_avg_clean_time">Average Clean Time (mins)</div>
                    <div class="chart-container" id="chart-machine-perf"></div>
                </div>

                <div class="glass-panel" style="display:flex; flex-direction:column; gap:20px;">
                    <div>
                        <h3 data-i18n="rep_productivity">Productivity (Worker Performance)</h3>
                        <p style="font-size:13px; color:var(--text-secondary); margin-top:4px;" data-i18n="rep_productivity_desc">Average duration taken by each worker.</p>
                        <div id="chart-worker-perf"></div>
                    </div>
                    <div style="border-top:1px solid var(--border-color); padding-top:16px;">
                        <h3 data-i18n="rep_supervisor_perf">Assigned Tasks by Supervisor</h3>
                        <div id="chart-supervisor-perf"></div>
                    </div>
                </div>
            </div>
            
            ${backupSettingsHTML}
        `;

        await this.loadReportsDataAndRender();
        i18n.translateDOM();
    },

    // --- 9. Dedicated WhatsApp (WAHA) View (Admin Password Protected) ---
    async renderWahaView() {
        const container = document.getElementById('view-content');
        try {
            const lock = await API.getWahaLockStatus();
            if (!lock || !lock.unlocked) {
                container.innerHTML = `
                    <div class="glass-panel" style="max-width:440px; margin:40px auto; padding:28px;">
                        <div style="display:flex; align-items:center; gap:10px; margin-bottom:10px;">
                            ${Icons.audit(20)}
                            <h3 data-i18n="waha_lock_title" style="margin:0;">Admin Password Required</h3>
                        </div>
                        <p data-i18n="waha_lock_desc" style="color:var(--text-secondary); font-size:13px; margin-bottom:18px;">Enter the Admin (Coordinator) password to unlock WhatsApp (WAHA) parameters and prevent accidental changes.</p>
                        <form onsubmit="App.handleUnlockWaha(event)">
                            <div class="form-group">
                                <label data-i18n="admin_password_label">Admin Password</label>
                                <input type="password" id="waha-unlock-password" class="form-control" required autofocus placeholder="••••••••">
                            </div>
                            <button type="submit" class="btn btn-primary" style="width:100%;" data-i18n="waha_lock_btn_unlock">Unlock WAHA Settings</button>
                        </form>
                    </div>
                `;
                i18n.translateDOM();
                return;
            }
        } catch (err) {
            container.innerHTML = `<div class="glass-panel"><p class="text-danger">${this.escapeHTML(err.message)}</p></div>`;
            return;
        }

        container.innerHTML = `
            <div class="flex-between" style="margin-bottom:16px; flex-wrap:wrap;">
                <span style="font-size:12px; color:var(--text-secondary);" data-i18n="waha_unlocked_banner">WAHA parameters unlocked for this session (auto-locks in 15 min)</span>
                <button type="button" class="btn btn-secondary btn-sm" onclick="App.handleLockWaha()" data-i18n="waha_lock_btn_lock">Lock Settings</button>
            </div>
            <div class="grid-2">
                <!-- Gateway & Event Configuration -->
                <div class="glass-panel">
                    <div class="flex-between" style="margin-bottom:12px;">
                        <div style="display:flex; align-items:center; gap:8px;">
                            ${Icons.messageSquare(16)}
                            <h3 data-i18n="waha_title">WhatsApp Notifications (WAHA)</h3>
                        </div>
                        <span id="waha-status-badge" class="status-badge badge-assigned">—</span>
                    </div>
                    <p data-i18n="waha_desc" style="color:var(--text-secondary); font-size:13px; margin-bottom:16px;">Send real-time WhatsApp alerts over your local WAHA gateway.</p>
                    <form id="waha-settings-form" onsubmit="App.handleSaveWahaSettings(event)">
                        <div class="form-group">
                            <label class="step-checklist-item" style="margin:0;">
                                <input type="checkbox" id="waha-enabled" class="step-checklist-checkbox">
                                <span data-i18n="waha_enable" style="color:var(--text-primary);">Enable WhatsApp notifications</span>
                            </label>
                        </div>
                        <div class="form-grid-2">
                            <div class="form-group" style="margin-bottom:12px;">
                                <label data-i18n="waha_url_label">WAHA Server URL</label>
                                <input type="url" id="waha-url" class="form-control" dir="ltr" placeholder="http://localhost:3000" required>
                            </div>
                            <div class="form-group" style="margin-bottom:12px;">
                                <label data-i18n="waha_session_label">Session Name</label>
                                <input type="text" id="waha-session" class="form-control" dir="ltr" placeholder="default" required>
                            </div>
                        </div>
                        <div class="form-grid-2">
                            <div class="form-group" style="margin-bottom:12px;">
                                <label data-i18n="waha_api_key_label">API Key (optional)</label>
                                <input type="password" id="waha-api-key" class="form-control" dir="ltr" placeholder="Optional WAHA X-Api-Key">
                            </div>
                            <div class="form-group" style="margin-bottom:12px;">
                                <label data-i18n="waha_country_code_label">Default Country Code</label>
                                <input type="text" id="waha-country-code" class="form-control" dir="ltr" placeholder="212">
                            </div>
                        </div>
                        <div class="form-grid-2">
                            <div class="form-group" style="margin-bottom:12px;">
                                <label data-i18n="waha_worker_lang_label">Worker / Team Message Language</label>
                                <select id="waha-worker-lang" class="form-control">
                                    <option value="auto" data-i18n="waha_worker_lang_auto">Auto (Each User's Language)</option>
                                    <option value="en">English</option>
                                    <option value="fr">Français</option>
                                    <option value="ar">العربية</option>
                                </select>
                            </div>
                            <div class="form-group" style="margin-bottom:12px; display:flex; align-items:flex-end;">
                                <label class="step-checklist-item" style="margin:0; width:100%;">
                                    <input type="checkbox" id="waha-send-images" class="step-checklist-checkbox">
                                    <span data-i18n="waha_send_images_label" style="color:var(--text-primary);">Include task photo in WhatsApp messages</span>
                                </label>
                            </div>
                        </div>
                        <div class="form-group" style="margin-bottom:16px;">
                            <label data-i18n="waha_events_label">Notification Events</label>
                            <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(220px, 1fr)); gap:8px; margin-top:4px;">
                                <label class="step-checklist-item" style="margin:0; align-items:flex-start;">
                                    <input type="checkbox" id="waha-ev-assigned" class="step-checklist-checkbox" style="margin-top:3px;">
                                    <span><span data-i18n="waha_ev_assigned" style="display:block; color:var(--text-primary);">Task assigned to worker</span><small data-i18n="waha_ev_assigned_hint" style="color:var(--text-muted); font-size:11px;">Sent to assigned worker &amp; supervisor</small></span>
                                </label>
                                <label class="step-checklist-item" style="margin:0; align-items:flex-start;">
                                    <input type="checkbox" id="waha-ev-submitted" class="step-checklist-checkbox" style="margin-top:3px;">
                                    <span><span data-i18n="waha_ev_submitted" style="display:block; color:var(--text-primary);">Task submitted for validation</span><small data-i18n="waha_ev_submitted_hint" style="color:var(--text-muted); font-size:11px;">Sent to validators &amp; task supervisor</small></span>
                                </label>
                                <label class="step-checklist-item" style="margin:0; align-items:flex-start;">
                                    <input type="checkbox" id="waha-ev-validated" class="step-checklist-checkbox" style="margin-top:3px;">
                                    <span><span data-i18n="waha_ev_validated" style="display:block; color:var(--text-primary);">Task approved or rejected</span><small data-i18n="waha_ev_validated_hint" style="color:var(--text-muted); font-size:11px;">Sent to assigned worker</small></span>
                                </label>
                                <label class="step-checklist-item" style="margin:0; align-items:flex-start;">
                                    <input type="checkbox" id="waha-ev-low-stock" class="step-checklist-checkbox" style="margin-top:3px;">
                                    <span><span data-i18n="waha_ev_low_stock" style="display:block; color:var(--text-primary);">Low stock alerts</span><small data-i18n="waha_ev_low_stock_hint" style="color:var(--text-muted); font-size:11px;">Sent to coordinators &amp; supervisors</small></span>
                                </label>
                            </div>
                        </div>
                        <div style="display:flex; gap:8px; flex-wrap:wrap;">
                            <button type="submit" class="btn btn-primary btn-sm" data-i18n="waha_btn_save">Save WAHA Settings</button>
                            <button type="button" class="btn btn-secondary btn-sm" onclick="App.handleCheckWahaStatus()" data-i18n="waha_btn_check">Check Connection</button>
                        </div>
                    </form>
                </div>

                <!-- QR Code Pairing & Test Message -->
                <div class="glass-panel" style="display:flex; flex-direction:column; gap:16px;">
                    <div>
                        <h3 data-i18n="waha_qr_title">Link WhatsApp Device (QR Code)</h3>
                        <p data-i18n="waha_qr_desc" style="color:var(--text-secondary); font-size:13px; margin-top:4px;">Start the WAHA session and scan the QR code with WhatsApp on your phone (Linked Devices).</p>
                    </div>
                    <div style="display:flex; gap:8px; flex-wrap:wrap;">
                        <button type="button" class="btn btn-primary btn-sm" onclick="App.handleStartWahaSession()" data-i18n="waha_btn_start_session">Start Session</button>
                        <button type="button" class="btn btn-secondary btn-sm" onclick="App.handleLoadWahaQr()" data-i18n="waha_btn_load_qr">Show QR Code</button>
                    </div>
                    <div id="waha-qr-box" style="min-height:180px; border:1px dashed var(--border-strong); border-radius:var(--radius-md); background:var(--bg-raised); display:flex; align-items:center; justify-content:center; padding:16px; text-align:center; color:var(--text-muted); font-size:13px;">
                        <span data-i18n="waha_qr_placeholder">Click "Start Session" then "Show QR Code" to pair WhatsApp</span>
                    </div>
                    <div style="border-top:1px solid var(--border-color); padding-top:16px; display:flex; flex-direction:column; gap:8px;">
                        <div style="display:flex; gap:8px; flex-wrap:wrap; align-items:center;">
                            <input type="tel" id="waha-test-phone" class="form-control" dir="ltr" style="flex:1; min-width:150px;" data-i18n="waha_test_placeholder" placeholder="+212600000000">
                            <button type="button" class="btn btn-secondary btn-sm" onclick="document.getElementById('waha-test-img-file').click()">
                                ${Icons.camera(14)} <span data-i18n="waha_test_attach_img">Attach Photo</span>
                            </button>
                            <button type="button" class="btn btn-secondary btn-sm" onclick="App.handleSendWahaTest()">
                                ${Icons.send(14)} <span data-i18n="waha_btn_test">Send Test</span>
                            </button>
                        </div>
                        <input type="file" id="waha-test-img-file" style="display:none;" accept="image/*" onchange="App.handlePhotoUpload(this, 'waha-test-img-preview', 'waha-test-img-data')">
                        <input type="hidden" id="waha-test-img-data">
                        <img id="waha-test-img-preview" style="display:none; max-height:80px; width:auto; border-radius:6px; border:1px solid var(--border-color); object-fit:cover; align-self:flex-start;">
                    </div>
                </div>
            </div>

            <!-- WhatsApp Group Notifications -->
            <div class="glass-panel mt-24">
                <div class="flex-between" style="margin-bottom:12px; flex-wrap:wrap; gap:8px;">
                    <div>
                        <h3 data-i18n="waha_group_title">WhatsApp Group Notifications</h3>
                        <p data-i18n="waha_group_desc" style="color:var(--text-secondary); font-size:12px; margin-top:4px;">Create a WhatsApp group on your phone, click Load Groups, select it, and choose which events are posted to the group.</p>
                    </div>
                    <div style="display:flex; gap:8px; flex-wrap:wrap;">
                        <button type="button" class="btn btn-secondary btn-sm" onclick="App.handleLoadWahaGroups()" data-i18n="waha_btn_load_groups">Load Groups</button>
                        <button type="button" class="btn btn-secondary btn-sm" onclick="App.handleSendWahaGroupTest()">${Icons.send(14)} <span data-i18n="waha_btn_test_group">Test Group</span></button>
                        <button type="button" class="btn btn-primary btn-sm" onclick="document.getElementById('waha-settings-form').requestSubmit()" data-i18n="waha_btn_save">Save WAHA Settings</button>
                    </div>
                </div>
                <div class="form-grid-2" style="margin-bottom:12px;">
                    <div class="form-group" style="margin-bottom:0;">
                        <label data-i18n="waha_group_id_label">WhatsApp Group ID (@g.us)</label>
                        <div style="display:flex; flex-direction:column; gap:8px;">
                            <select id="waha-group-picker" class="form-control" style="display:none;" onchange="if(this.value) document.getElementById('waha-group-id').value = this.value;"></select>
                            <input type="text" id="waha-group-id" class="form-control" dir="ltr" placeholder="120363000000000000@g.us">
                        </div>
                    </div>
                    <div class="form-group" style="margin-bottom:0;">
                        <label data-i18n="waha_group_lang_label">Group Message Language</label>
                        <select id="waha-group-lang" class="form-control">
                            <option value="en">English</option>
                            <option value="fr">Français</option>
                            <option value="ar">العربية</option>
                        </select>
                    </div>
                </div>
                <div class="form-group" style="margin-bottom:0;">
                    <label data-i18n="waha_group_events_label">Events to Post to Group</label>
                    <div style="display:grid; grid-template-columns: repeat(auto-fit, minmax(200px, 1fr)); gap:6px; margin-top:4px;">
                        <label class="step-checklist-item" style="margin:0;"><input type="checkbox" id="waha-group-assigned" class="step-checklist-checkbox"><span data-i18n="waha_ev_assigned">Task assigned to worker</span></label>
                        <label class="step-checklist-item" style="margin:0;"><input type="checkbox" id="waha-group-submitted" class="step-checklist-checkbox"><span data-i18n="waha_ev_submitted">Task submitted for validation</span></label>
                        <label class="step-checklist-item" style="margin:0;"><input type="checkbox" id="waha-group-validated" class="step-checklist-checkbox"><span data-i18n="waha_ev_validated">Task approved or rejected</span></label>
                        <label class="step-checklist-item" style="margin:0;"><input type="checkbox" id="waha-group-low-stock" class="step-checklist-checkbox"><span data-i18n="waha_ev_low_stock">Low stock alerts</span></label>
                    </div>
                </div>
            </div>

            <!-- Custom Message Templates -->
            <div class="glass-panel mt-24">
                <div class="flex-between" style="margin-bottom:12px; flex-wrap:wrap; gap:8px;">
                    <div>
                        <h3 data-i18n="waha_templates_title">Custom Message Templates</h3>
                        <p data-i18n="waha_templates_desc" style="color:var(--text-secondary); font-size:12px; margin-top:4px;">Leave any template blank to use the default message. Available placeholders: {task_id}, {protocol}, {machine}, {worker}, {supervisor}, {reason}, {item}, {stock}, {min_stock}, {unit}</p>
                    </div>
                    <div style="display:flex; gap:8px;">
                        <button type="button" class="btn btn-secondary btn-sm" onclick="App.clearWahaTemplates()" data-i18n="waha_btn_reset_templates">Reset to Defaults</button>
                        <button type="button" class="btn btn-primary btn-sm" onclick="document.getElementById('waha-settings-form').requestSubmit()" data-i18n="waha_btn_save">Save WAHA Settings</button>
                    </div>
                </div>
                <div class="grid-2" style="gap:14px;">
                    <div class="form-group" style="margin-bottom:0;">
                        <label data-i18n="waha_tpl_assigned">Task Assigned Message</label>
                        <textarea id="waha-tpl-assigned" class="form-control" rows="3" placeholder="New Sanitation Task #{task_id}&#10;Protocol: {protocol}&#10;Location: {machine}&#10;Assigned by: {supervisor}"></textarea>
                    </div>
                    <div class="form-group" style="margin-bottom:0;">
                        <label data-i18n="waha_tpl_submitted">Task Submitted for Validation Message</label>
                        <textarea id="waha-tpl-submitted" class="form-control" rows="3" placeholder="Task Ready for Validation #{task_id}&#10;Protocol: {protocol}&#10;Location: {machine}&#10;Worker: {worker}"></textarea>
                    </div>
                    <div class="form-group" style="margin-bottom:0;">
                        <label data-i18n="waha_tpl_approved">Task Approved Message</label>
                        <textarea id="waha-tpl-approved" class="form-control" rows="3" placeholder="Task #{task_id} Approved&#10;Protocol: {protocol}&#10;Location: {machine}"></textarea>
                    </div>
                    <div class="form-group" style="margin-bottom:0;">
                        <label data-i18n="waha_tpl_rejected">Task Rejected Message</label>
                        <textarea id="waha-tpl-rejected" class="form-control" rows="3" placeholder="Task #{task_id} Rejected&#10;Protocol: {protocol}&#10;Location: {machine}&#10;Reason: {reason}"></textarea>
                    </div>
                    <div class="form-group" style="margin-bottom:0;">
                        <label data-i18n="waha_tpl_low_stock">Low Stock Alert Message</label>
                        <textarea id="waha-tpl-low-stock" class="form-control" rows="3" placeholder="Low Stock Alert&#10;Item: {item}&#10;Remaining: {stock} {unit} (min: {min_stock})"></textarea>
                    </div>
                </div>
            </div>

            <!-- Team WhatsApp Phone Readiness -->
            <div class="glass-panel mt-24">
                <div class="flex-between" style="margin-bottom:12px;">
                    <div>
                        <h3 data-i18n="waha_recipients_title">Team WhatsApp Numbers</h3>
                        <p data-i18n="waha_recipients_desc" style="color:var(--text-secondary); font-size:13px; margin-top:4px;">Users need a WhatsApp phone number (with country code) to receive notifications.</p>
                    </div>
                    ${this.hasScreenPermission('users') ? `<button type="button" class="btn btn-secondary btn-sm" onclick="App.switchView('users')" data-i18n="nav_users">User Accounts</button>` : ''}
                </div>
                <div class="table-container">
                    <table>
                        <thead>
                            <tr>
                                <th data-i18n="name_label">Name</th>
                                <th data-i18n="type">Role</th>
                                <th data-i18n="phone_label">WhatsApp Phone</th>
                            </tr>
                        </thead>
                        <tbody id="waha-recipients-tbody">
                            <tr><td colspan="3" style="text-align:center; color:var(--text-muted);" data-i18n="loading">Loading...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>

            <!-- Recent WhatsApp Delivery Log -->
            <div class="glass-panel mt-24">
                <div class="flex-between" style="margin-bottom:12px;">
                    <h3 data-i18n="waha_logs_title">Recent WhatsApp Delivery Log</h3>
                    <button type="button" class="btn btn-secondary btn-sm" onclick="App.loadWahaDeliveryLogs()" data-i18n="waha_btn_refresh_logs">Refresh Log</button>
                </div>
                <div class="table-container">
                    <table>
                        <thead>
                            <tr>
                                <th data-i18n="created_at">Time</th>
                                <th data-i18n="status">Status</th>
                                <th data-i18n="audit_details">Details</th>
                            </tr>
                        </thead>
                        <tbody id="waha-logs-tbody">
                            <tr><td colspan="3" style="text-align:center; color:var(--text-muted);" data-i18n="loading">Loading...</td></tr>
                        </tbody>
                    </table>
                </div>
            </div>
        `;

        await this.loadWahaSettingsIntoUI();
        await this.loadWahaRecipientsTable();
        await this.loadWahaDeliveryLogs();
        i18n.translateDOM();
    },

    async loadWahaRecipientsTable() {
        const tbody = document.getElementById('waha-recipients-tbody');
        if (!tbody) return;
        try {
            const users = await API.getUsers();
            const activeUsers = (users || []).filter(u => u.is_active);
            tbody.innerHTML = activeUsers.map(u => `
                <tr>
                    <td data-label="${this.escapeHTML(i18n.t('name_label'))}" style="font-weight:500;"><bdi>${this.escapeHTML(u.name)}</bdi> <span style="color:var(--text-muted); font-size:12px;"><bdi dir="ltr">@${this.escapeHTML(u.username)}</bdi></span></td>
                    <td data-label="${this.escapeHTML(i18n.t('type'))}"><span class="user-role-${this.escapeHTML(u.role)}">${this.escapeHTML(i18n.t(u.role))}</span></td>
                    <td data-label="${this.escapeHTML(i18n.t('phone_label'))}">
                        ${u.phone
                            ? `<span class="mono-num"><bdi dir="ltr">${this.escapeHTML(u.phone)}</bdi></span>`
                            : `<span class="status-badge badge-assigned" data-i18n="waha_missing_phone">${this.escapeHTML(i18n.t('waha_missing_phone'))}</span>`
                        }
                    </td>
                </tr>
            `).join('');
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="3" class="text-danger">${this.escapeHTML(err.message)}</td></tr>`;
        }
    },

    async handleUnlockWaha(e) {
        e.preventDefault();
        const pwd = document.getElementById('waha-unlock-password')?.value || '';
        if (!pwd) return;
        try {
            const res = await API.unlockWaha(pwd);
            this.showToast(res.message || i18n.t('toast_waha_unlocked'), 'success');
            await this.renderWahaView();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleLockWaha() {
        try {
            await API.lockWaha();
            this.showToast(i18n.t('toast_waha_locked'), 'info');
            await this.renderWahaView();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleStartWahaSession() {
        try {
            const res = await API.startWahaSession();
            this.showToast(res.message || i18n.t('toast_waha_session_started'), 'success');
            await this.handleCheckWahaStatus();
            setTimeout(() => this.handleLoadWahaQr(), 1500);
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleLoadWahaQr() {
        const box = document.getElementById('waha-qr-box');
        if (box) box.textContent = 'Loading QR code...';
        try {
            const res = await API.getWahaQr();
            if (res && res.qr_data_url && box) {
                box.innerHTML = `<img src="${res.qr_data_url}" alt="WAHA WhatsApp QR Code" style="max-width:220px; width:100%; border-radius:8px; background:#fff; padding:8px;">`;
            } else if (box) {
                box.textContent = (res && res.message) || 'QR code not available';
            }
        } catch (err) {
            if (box) box.textContent = err.message;
            this.showToast(err.message, 'warning');
        }
    },

    async loadWahaSettingsIntoUI() {
        try {
            const s = await API.getWahaSettings();
            if (!s) return;
            const setVal = (id, v) => { const el = document.getElementById(id); if (el) el.value = v; };
            const setChk = (id, v) => { const el = document.getElementById(id); if (el) el.checked = Boolean(v); };
            setChk('waha-enabled', s.waha_enabled);
            setVal('waha-url', s.waha_url || 'http://localhost:3000');
            setVal('waha-session', s.waha_session || 'default');
            setVal('waha-country-code', s.waha_default_country_code || '212');
            const keyEl = document.getElementById('waha-api-key');
            if (keyEl) {
                keyEl.value = '';
                keyEl.placeholder = s.has_api_key ? '•••••••• (saved)' : 'Optional WAHA X-Api-Key';
            }
            setChk('waha-ev-assigned', s.waha_notify_assigned);
            setChk('waha-ev-submitted', s.waha_notify_submitted);
            setChk('waha-ev-validated', s.waha_notify_validated);
            setChk('waha-ev-low-stock', s.waha_notify_low_stock);
            setVal('waha-worker-lang', s.waha_worker_lang || 'auto');
            setChk('waha-send-images', s.waha_send_images !== false);
            setVal('waha-group-id', s.waha_group_id || '');
            setVal('waha-group-lang', s.waha_group_lang || 'en');
            setChk('waha-group-assigned', s.waha_group_assigned);
            setChk('waha-group-submitted', s.waha_group_submitted);
            setChk('waha-group-validated', s.waha_group_validated);
            setChk('waha-group-low-stock', s.waha_group_low_stock);
            setVal('waha-tpl-assigned', s.waha_tpl_assigned || '');
            setVal('waha-tpl-submitted', s.waha_tpl_submitted || '');
            setVal('waha-tpl-approved', s.waha_tpl_validated_approved || '');
            setVal('waha-tpl-rejected', s.waha_tpl_validated_rejected || '');
            setVal('waha-tpl-low-stock', s.waha_tpl_low_stock || '');
            const testPhone = document.getElementById('waha-test-phone');
            if (testPhone && !testPhone.value && this.state.currentUser?.phone) {
                testPhone.value = this.state.currentUser.phone;
            }
        } catch (err) {
            console.error('Failed to load WAHA settings:', err);
        }
    },

    async handleLoadWahaGroups() {
        const picker = document.getElementById('waha-group-picker');
        try {
            const res = await API.getWahaGroups();
            const groups = (res && res.groups) || [];
            if (picker) {
                if (groups.length > 0) {
                    const currentId = document.getElementById('waha-group-id')?.value.trim() || '';
                    picker.innerHTML = `<option value="">-- ${this.escapeHTML(i18n.t('waha_select_group'))} (${groups.length}) --</option>` +
                        groups.map(g => `<option value="${this.escapeHTML(g.id)}" ${g.id === currentId ? 'selected' : ''}>${this.escapeHTML(g.name)}</option>`).join('');
                    picker.style.display = 'block';
                } else {
                    picker.style.display = 'none';
                }
            }
            this.showToast(res.message || `${groups.length}`, groups.length > 0 ? 'success' : 'warning');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleSendWahaGroupTest() {
        const groupId = document.getElementById('waha-group-id')?.value.trim();
        if (!groupId) {
            this.showToast(i18n.t('toast_waha_enter_group'), 'warning');
            return;
        }
        try {
            const res = await API.sendWahaTest(groupId, 'Test group notification from Sanitation Operations.');
            this.showToast(res.message || i18n.t('toast_waha_group_test_sent'), 'success');
            await this.loadWahaDeliveryLogs();
        } catch (err) {
            this.showToast(err.message, 'error');
            await this.loadWahaDeliveryLogs();
        }
    },

    clearWahaTemplates() {
        ['waha-tpl-assigned', 'waha-tpl-submitted', 'waha-tpl-approved', 'waha-tpl-rejected', 'waha-tpl-low-stock'].forEach(id => {
            const el = document.getElementById(id);
            if (el) el.value = '';
        });
        this.showToast(i18n.t('toast_waha_templates_cleared'), 'info');
    },

    async loadWahaDeliveryLogs() {
        const tbody = document.getElementById('waha-logs-tbody');
        if (!tbody) return;
        try {
            const logs = await API.getWahaLogs();
            if (!logs || logs.length === 0) {
                tbody.innerHTML = `<tr><td colspan="3" style="text-align:center; color:var(--text-muted);" data-i18n="no_data">${this.escapeHTML(i18n.t('no_data'))}</td></tr>`;
                return;
            }
            tbody.innerHTML = logs.map(l => {
                const badgeClass = l.action === 'WAHA_SENT' || l.action === 'TEST_WAHA_MESSAGE'
                    ? 'badge-active'
                    : (l.action === 'WAHA_SKIPPED' ? 'badge-assigned' : 'badge-inactive');
                const ts = l.created_at || l.timestamp || '';
                return `
                    <tr>
                        <td data-label="${this.escapeHTML(i18n.t('created_at'))}" class="mono-num" style="white-space:nowrap;">${this.escapeHTML(ts ? new Date(ts).toLocaleString(i18n.currentLang) : '')}</td>
                        <td data-label="${this.escapeHTML(i18n.t('status'))}"><span class="status-badge ${badgeClass}">${this.escapeHTML(l.action)}</span></td>
                        <td data-label="${this.escapeHTML(i18n.t('audit_details'))}" style="font-size:13px;"><bdi>${this.escapeHTML(l.details || '')}</bdi></td>
                    </tr>
                `;
            }).join('');
        } catch (err) {
            tbody.innerHTML = `<tr><td colspan="3" class="text-danger">${this.escapeHTML(err.message)}</td></tr>`;
        }
    },

    async handleSaveWahaSettings(e) {
        e.preventDefault();
        const payload = {
            waha_enabled: document.getElementById('waha-enabled').checked,
            waha_url: document.getElementById('waha-url').value.trim(),
            waha_session: document.getElementById('waha-session').value.trim(),
            waha_default_country_code: (document.getElementById('waha-country-code')?.value || '212').trim(),
            waha_notify_assigned: document.getElementById('waha-ev-assigned').checked,
            waha_notify_submitted: document.getElementById('waha-ev-submitted').checked,
            waha_notify_validated: document.getElementById('waha-ev-validated').checked,
            waha_notify_low_stock: document.getElementById('waha-ev-low-stock').checked,
            waha_worker_lang: document.getElementById('waha-worker-lang')?.value || 'auto',
            waha_send_images: Boolean(document.getElementById('waha-send-images')?.checked),
            waha_group_id: (document.getElementById('waha-group-id')?.value || '').trim(),
            waha_group_lang: document.getElementById('waha-group-lang')?.value || 'en',
            waha_group_assigned: Boolean(document.getElementById('waha-group-assigned')?.checked),
            waha_group_submitted: Boolean(document.getElementById('waha-group-submitted')?.checked),
            waha_group_validated: Boolean(document.getElementById('waha-group-validated')?.checked),
            waha_group_low_stock: Boolean(document.getElementById('waha-group-low-stock')?.checked),
            waha_tpl_assigned: document.getElementById('waha-tpl-assigned')?.value || '',
            waha_tpl_submitted: document.getElementById('waha-tpl-submitted')?.value || '',
            waha_tpl_validated_approved: document.getElementById('waha-tpl-approved')?.value || '',
            waha_tpl_validated_rejected: document.getElementById('waha-tpl-rejected')?.value || '',
            waha_tpl_low_stock: document.getElementById('waha-tpl-low-stock')?.value || '',
        };
        const apiKey = document.getElementById('waha-api-key').value.trim();
        if (apiKey) payload.waha_api_key = apiKey;

        try {
            await API.updateWahaSettings(payload);
            this.showToast(i18n.t('toast_waha_saved'), 'success');
            await this.loadWahaSettingsIntoUI();
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async handleCheckWahaStatus() {
        const badge = document.getElementById('waha-status-badge');
        if (badge) badge.textContent = '...';
        try {
            const res = await API.getWahaStatus();
            if (badge) {
                badge.textContent = res.status || 'UNKNOWN';
                badge.className = `status-badge ${res.connected ? 'badge-active' : 'badge-inactive'}`;
            }
            this.showToast(res.message, res.connected ? 'success' : 'warning');
        } catch (err) {
            if (badge) {
                badge.textContent = 'ERROR';
                badge.className = 'status-badge badge-inactive';
            }
            this.showToast(err.message, 'error');
        }
    },

    async handleSendWahaTest() {
        const phone = document.getElementById('waha-test-phone')?.value.trim();
        if (!phone) {
            this.showToast(i18n.t('toast_waha_enter_phone'), 'warning');
            return;
        }
        const image = document.getElementById('waha-test-img-data')?.value || null;
        try {
            const res = await API.sendWahaTest(phone, undefined, image);
            this.showToast(res.message || i18n.t('toast_waha_test_sent'), 'success');
            await this.loadWahaDeliveryLogs();
        } catch (err) {
            this.showToast(err.message, 'error');
            await this.loadWahaDeliveryLogs();
        }
    },

    async loadReportsDataAndRender(filters = {}) {
        try {
            const stats = await API.getReports(filters);

            const avgDurationEl = document.getElementById('kpi-avg-duration');
            const passRateEl = document.getElementById('kpi-pass-rate');
            const completedEl = document.getElementById('kpi-completed-tasks');

            if (avgDurationEl) avgDurationEl.textContent = `${stats.avg_task_duration} ${i18n.t('min_label')}`;
            if (passRateEl) passRateEl.textContent = `${stats.validation_rate}%`;
            if (completedEl) completedEl.textContent = `${stats.status_counts.completed || 0}`;

            // Primary wide bar chart: Machine cycle durations
            this.renderBarChart('chart-machine-perf', stats.machine_performance.map(m => ({
                label: m.name,
                value: m.avg_time
            })));

            // Compact ranked lists: Worker & Supervisor breakdown
            this.renderRankedList('chart-worker-perf', stats.worker_performance.map(w => ({
                label: w.name,
                value: w.avg_time
            })), i18n.t('min_label'));

            this.renderRankedList('chart-supervisor-perf', stats.supervisor_performance.map(s => ({
                label: s.name,
                value: s.tasks_assigned
            })), '');

        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    applyReportsFilters() {
        const start_date = document.getElementById('rep-start-date').value;
        const end_date = document.getElementById('rep-end-date').value;
        this.loadReportsDataAndRender({ start_date, end_date });
    },

    resetReportsFilters() {
        const startDateInput = document.getElementById('rep-start-date');
        const endDateInput = document.getElementById('rep-end-date');
        if (startDateInput) startDateInput.value = '';
        if (endDateInput) endDateInput.value = '';
        this.loadReportsDataAndRender({});
    },

    async triggerManualBackup() {
        if (!confirm(i18n.t('confirm_backup'))) return;
        try {
            await API.triggerBackup();
            this.showToast(i18n.t('success_backup'), 'success');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async exportReportsToExcel() {
        try {
            const params = new URLSearchParams();
            const start_date = document.getElementById('rep-start-date')?.value || '';
            const end_date = document.getElementById('rep-end-date')?.value || '';
            if (start_date) params.append('start_date', start_date);
            if (end_date) params.append('end_date', end_date);
            const qs = params.toString() ? `?${params.toString()}` : '';
            await API.downloadFile(`/api/reports/export${qs}`, 'Sanitation_Report.xlsx');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async exportInventoryToExcel() {
        try {
            await API.downloadFile('/api/inventory/export', 'Inventory_Catalog.xlsx');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async exportAuditToExcel() {
        try {
            const params = new URLSearchParams();
            const start_date = document.getElementById('audit-start-date')?.value || '';
            const end_date = document.getElementById('audit-end-date')?.value || '';
            const username = document.getElementById('audit-user-select')?.value || '';
            if (start_date) params.append('start_date', start_date);
            if (end_date) params.append('end_date', end_date);
            if (username) params.append('username', username);
            const qs = params.toString() ? `?${params.toString()}` : '';
            await API.downloadFile(`/api/audit/export${qs}`, 'Audit_Trail.xlsx');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async exportConsumptionsToExcel() {
        try {
            await API.downloadFile('/api/inventory/logs/export', 'Consumption_Logs.xlsx');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    },

    async exportTasksToExcel() {
        try {
            await API.downloadFile('/api/tasks/export', 'Sanitation_Tasks.xlsx');
        } catch (err) {
            this.showToast(err.message, 'error');
        }
    }
};

// Start
App.init();
window.App = App;
