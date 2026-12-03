/* =========================================================
   WEATHER XPOSE - REGISTRATION CONTROLLER (API CONNECTED)
   ========================================================= */

// --- DOM Elements ---
const userTab = document.getElementById("userTab");
const adminTab = document.getElementById("adminTab");

const userForm = document.getElementById("userForm");
const adminForm = document.getElementById("adminForm");

const themeToggle = document.getElementById("themeToggle");

const getLocationBtn = document.getElementById("getLocation");
const userLocation = document.getElementById("userLocation");

const userRegisterForm = document.getElementById("userRegisterForm");
const adminRegisterForm = document.getElementById("adminRegisterForm");

const userSendOtpBtn = document.getElementById("userSendOtpBtn");
const userVerifyOtp = document.getElementById("userVerifyOtp");
const adminSendOtpBtn = document.getElementById("adminSendOtpBtn");
const adminVerifyOtp = document.getElementById("adminVerifyOtp");

const userOtpMessage = document.getElementById("userOtpMessage");
const adminOtpMessage = document.getElementById("adminOtpMessage");

// GPS cache
let resolvedLatitude = null;
let resolvedLongitude = null;

// OTP verification state tracking
let isUserOtpVerified = false;
let isAdminOtpVerified = false;
let userCooldownTimer = null;
let adminCooldownTimer = null;

/* ================= ACCOUNT TYPE SWITCHING ================= */

userTab.addEventListener("click", function () {
    userTab.classList.add("active");
    adminTab.classList.remove("active");
    userForm.classList.remove("hidden");
    adminForm.classList.add("hidden");
});

adminTab.addEventListener("click", function () {
    adminTab.classList.add("active");
    userTab.classList.remove("active");
    adminForm.classList.remove("hidden");
    userForm.classList.add("hidden");
});

/* ================= THEME TOGGLE ================= */

function applyTheme() {
    const savedTheme = localStorage.getItem("weatherxpose-theme");
    if (savedTheme === "light") {
        document.body.classList.add("light");
        if (themeToggle) {
            themeToggle.innerHTML = '<i class="fas fa-sun"></i><span>Light</span>';
        }
    } else {
        document.body.classList.remove("light");
        if (themeToggle) {
            themeToggle.innerHTML = '<i class="fas fa-moon"></i><span>Dark</span>';
        }
    }
}

if (themeToggle) {
    themeToggle.addEventListener("click", function () {
        document.body.classList.toggle("light");
        const isLight = document.body.classList.contains("light");
        localStorage.setItem("weatherxpose-theme", isLight ? "light" : "dark");
        applyTheme();
    });
}
applyTheme();

/* ================= PASSWORD VISIBILITY ================= */

document.querySelectorAll(".password-toggle").forEach(function (button) {
    button.addEventListener("click", function () {
        const targetId = button.dataset.target;
        const input = document.getElementById(targetId);
        const icon = button.querySelector("i");

        if (input.type === "password") {
            input.type = "text";
            icon.classList.remove("fa-eye");
            icon.classList.add("fa-eye-slash");
        } else {
            input.type = "password";
            icon.classList.remove("fa-eye-slash");
            icon.classList.add("fa-eye");
        }
    });
});

/* ================= GPS LOCATION RESOLVER ================= */

if (getLocationBtn) {
    getLocationBtn.addEventListener("click", function () {
        if (!navigator.geolocation) {
            showNotice("Geolocation is not supported by your browser.", "warning");
            return;
        }

        getLocationBtn.disabled = true;
        getLocationBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Locating...';

        navigator.geolocation.getCurrentPosition(
            async function (position) {
                const lat = position.coords.latitude;
                const lon = position.coords.longitude;
                resolvedLatitude = lat;
                resolvedLongitude = lon;

                try {
                    // Call backend OSM reverse geocoder
                    const geo = await AuthAPI.resolveLocation(lat, lon);
                    userLocation.value = geo.formatted_location || `${geo.city}, ${geo.state}`;
                    getLocationBtn.innerHTML = '<i class="fas fa-check"></i> Located';
                    showNotice(`Location resolved: ${userLocation.value}`, "success");
                } catch (err) {
                    console.warn("Backend reverse geocode fallback:", err);
                    userLocation.value = `${lat.toFixed(4)}, ${lon.toFixed(4)}`;
                    getLocationBtn.innerHTML = '<i class="fas fa-check"></i> Located';
                } finally {
                    getLocationBtn.disabled = false;
                }
            },
            function (err) {
                console.warn("Geolocation permission error:", err);
                getLocationBtn.disabled = false;
                getLocationBtn.innerHTML = '<i class="fas fa-crosshairs"></i> Current';
                showNotice("Location access denied. Please enter your city manually.", "warning");
            },
            { timeout: 10000, enableHighAccuracy: true }
        );
    });
}

/* ================= OTP COOLDOWN & CONTROLS HELPER ================= */

function startOtpCooldown(buttonElement, durationSeconds = 30, onComplete = null) {
    let remaining = durationSeconds;
    buttonElement.disabled = true;

    const interval = setInterval(() => {
        buttonElement.innerHTML = `<i class="fas fa-clock"></i> <span>${remaining}s</span>`;
        remaining--;

        if (remaining < 0) {
            clearInterval(interval);
            buttonElement.disabled = false;
            buttonElement.innerHTML = '<i class="fas fa-paper-plane"></i> <span>Resend OTP</span>';
            if (onComplete) onComplete();
        }
    }, 1000);

    return interval;
}

function setupEmailOtpControls({ emailInputId, otpInputId, sendBtn, verifyBtn, msgEl, timerGetter, timerSetter, onVerifiedChange }) {
    const emailInput = document.getElementById(emailInputId);
    const otpInput = document.getElementById(otpInputId);
    let lastSentEmail = null;

    function resetVerifyState() {
        onVerifiedChange(false);
        if (verifyBtn) {
            verifyBtn.disabled = false;
            verifyBtn.classList.remove("verified");
            verifyBtn.innerHTML = '<i class="fas fa-check"></i> <span>Verify</span>';
        }
    }

    if (otpInput) {
        otpInput.addEventListener("input", function () {
            this.value = this.value.replace(/\D/g, "").slice(0, 6);
            resetVerifyState();
        });
    }

    if (emailInput) {
        emailInput.addEventListener("input", function () {
            const current = this.value.trim().toLowerCase();
            if (lastSentEmail && lastSentEmail !== current) {
                lastSentEmail = null;
                const activeTimer = timerGetter();
                if (activeTimer) {
                    clearInterval(activeTimer);
                    timerSetter(null);
                }
                if (sendBtn) {
                    sendBtn.disabled = false;
                    sendBtn.innerHTML = '<i class="fas fa-paper-plane"></i> <span>Send OTP</span>';
                }
            }
            resetVerifyState();
        });
    }

    if (sendBtn) {
        sendBtn.addEventListener("click", async function () {
            const email = emailInput ? emailInput.value.trim().toLowerCase() : "";
            if (!email || !email.includes("@")) {
                msgEl.textContent = "Please enter a valid email address first.";
                msgEl.style.color = "#fb7185";
                return;
            }

            const activeTimer = timerGetter();
            if (activeTimer) {
                clearInterval(activeTimer);
                timerSetter(null);
            }

            const isResend = lastSentEmail === email;
            sendBtn.disabled = true;
            sendBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> <span>Sending...</span>';
            msgEl.textContent = "Sending verification code...";
            msgEl.style.color = "#94a3b8";

            try {
                const res = isResend
                    ? await AuthAPI.resendEmailOtp(email)
                    : await AuthAPI.sendEmailOtp(email);
                lastSentEmail = email;
                msgEl.textContent = `Verification code sent to ${email} (valid 10 mins).`;
                msgEl.style.color = "#34d399";
                showNotice(`OTP dispatched to ${email}`, "success");
                const timer = startOtpCooldown(sendBtn, res.cooldown_seconds || 30, () => timerSetter(null));
                timerSetter(timer);
            } catch (err) {
                sendBtn.disabled = false;
                sendBtn.innerHTML = isResend
                    ? '<i class="fas fa-paper-plane"></i> <span>Resend OTP</span>'
                    : '<i class="fas fa-paper-plane"></i> <span>Send OTP</span>';
                msgEl.textContent = err.message || "Failed to send OTP.";
                msgEl.style.color = "#fb7185";
                showNotice(err.message || "Failed to send OTP", "error");
            }
        });
    }

    if (verifyBtn) {
        verifyBtn.addEventListener("click", async function () {
            const email = emailInput ? emailInput.value.trim().toLowerCase() : "";
            const otp = otpInput ? otpInput.value.trim() : "";

            if (!email || !email.includes("@")) {
                msgEl.textContent = "Please enter your email.";
                msgEl.style.color = "#fb7185";
                return;
            }

            if (!/^\d{6}$/.test(otp)) {
                msgEl.textContent = "Please enter a valid 6-digit OTP.";
                msgEl.style.color = "#fb7185";
                return;
            }

            verifyBtn.disabled = true;
            verifyBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> <span>Checking...</span>';

            try {
                await AuthAPI.verifyOtp(email, otp);
                onVerifiedChange(true);
                msgEl.textContent = "Email OTP verified successfully!";
                msgEl.style.color = "#34d399";
                verifyBtn.classList.add("verified");
                verifyBtn.innerHTML = '<i class="fas fa-check-circle"></i> <span>Verified</span>';
                showNotice("Email verified successfully!", "success");
            } catch (err) {
                resetVerifyState();
                msgEl.textContent = err.message || "Invalid or expired OTP.";
                msgEl.style.color = "#fb7185";
                showNotice(err.message || "Invalid OTP code", "error");
            }
        });
    }
}

setupEmailOtpControls({
    emailInputId: "userEmail",
    otpInputId: "userOtp",
    sendBtn: userSendOtpBtn,
    verifyBtn: userVerifyOtp,
    msgEl: userOtpMessage,
    timerGetter: () => userCooldownTimer,
    timerSetter: (t) => { userCooldownTimer = t; },
    onVerifiedChange: (v) => { isUserOtpVerified = v; },
});

setupEmailOtpControls({
    emailInputId: "adminEmail",
    otpInputId: "adminOtp",
    sendBtn: adminSendOtpBtn,
    verifyBtn: adminVerifyOtp,
    msgEl: adminOtpMessage,
    timerGetter: () => adminCooldownTimer,
    timerSetter: (t) => { adminCooldownTimer = t; },
    onVerifiedChange: (v) => { isAdminOtpVerified = v; },
});

/* ================= USER REGISTRATION SUBMIT ================= */

userRegisterForm.addEventListener("submit", async function (event) {
    event.preventDefault();

    const name = document.getElementById("userName").value.trim();
    const email = document.getElementById("userEmail").value.trim().toLowerCase();
    const password = document.getElementById("userPassword").value;
    const confirmPassword = document.getElementById("userConfirmPassword").value;
    const otp = document.getElementById("userOtp").value.trim();
    const location = userLocation.value.trim();

    if (!name || !email || !password) {
        showNotice("Please fill in all required fields.", "warning");
        return;
    }

    if (password.length < 6) {
        showNotice("Password must be at least 6 characters long.", "warning");
        return;
    }

    if (password !== confirmPassword) {
        showNotice("Passwords do not match.", "error");
        return;
    }

    if (!otp || otp.length !== 6) {
        showNotice("Please enter the 6-digit email OTP.", "warning");
        return;
    }

    const submitBtn = userRegisterForm.querySelector('button[type="submit"]');
    submitBtn.disabled = true;
    submitBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Creating Account...';

    try {
        const payload = {
            name,
            email,
            password,
            email_otp: otp,
            location: location || "India",
            latitude: resolvedLatitude,
            longitude: resolvedLongitude,
        };

        const result = await AuthAPI.registerUser(payload);

        // Store JWT token and session details
        setAuthToken(result.access_token);
        localStorage.setItem("weatherxpose-login-status", "logged-in");
        localStorage.setItem("weatherxpose-user-role", "user");
        localStorage.setItem("weatherxpose-user-email", email);
        localStorage.setItem("weatherxpose-user-name", name);
        localStorage.setItem("weatherxpose-location", location || "India");

        showNotice("User account registered successfully!", "success");

        submitBtn.innerHTML = '<i class="fas fa-check"></i> Registered!';
        setTimeout(() => {
            window.location.href = "user-reports.html";
        }, 1000);
    } catch (err) {
        submitBtn.disabled = false;
        submitBtn.innerHTML = '<i class="fas fa-user-plus"></i> Create User Account';
        showNotice(err.message || "Registration failed. Please try again.", "error");
    }
});

/* ================= ADMIN REGISTRATION SUBMIT ================= */

adminRegisterForm.addEventListener("submit", async function (event) {
    event.preventDefault();

    const name = document.getElementById("adminName").value.trim();
    const email = document.getElementById("adminEmail").value.trim().toLowerCase();
    const password = document.getElementById("adminPassword").value;
    const confirmPassword = document.getElementById("adminConfirmPassword").value;
    const authorizedCode = document.getElementById("authorizedCode").value.trim();
    const otp = document.getElementById("adminOtp").value.trim();
    const permissionRaw = document.getElementById("permissionLevel").value;

    if (!name || !email || !password || !authorizedCode) {
        showNotice("Please fill in all required fields.", "warning");
        return;
    }

    if (password.length < 6) {
        showNotice("Password must be at least 6 characters long.", "warning");
        return;
    }

    if (password !== confirmPassword) {
        showNotice("Passwords do not match.", "error");
        return;
    }

    if (!otp || otp.length !== 6) {
        showNotice("Please enter the 6-digit email OTP.", "warning");
        return;
    }

    if (!permissionRaw) {
        showNotice("Please select an administrator permission level.", "warning");
        return;
    }

    // Normalize role string to backend enum ("Reviewer" or "Super Admin")
    const permission = permissionRaw === "super-admin" ? "Super Admin" : "Reviewer";

    const submitBtn = adminRegisterForm.querySelector('button[type="submit"]');
    submitBtn.disabled = true;
    submitBtn.innerHTML = '<i class="fas fa-spinner fa-spin"></i> Creating Admin Account...';

    try {
        const payload = {
            name,
            email,
            password,
            admin_auth_code: authorizedCode,
            email_otp: otp,
            permission_level: permission,
        };

        const result = await AuthAPI.registerAdmin(payload);

        // Store JWT token and session details
        setAuthToken(result.access_token);
        localStorage.setItem("weatherxpose-login-status", "logged-in");
        localStorage.setItem("weatherxpose-user-role", "admin");
        localStorage.setItem("weatherxpose-admin-email", email);
        localStorage.setItem("weatherxpose-admin-name", name);
        localStorage.setItem("weatherxpose-admin-role", permissionRaw);
        localStorage.setItem("weatherxpose-admin-permission", permission);

        showNotice("Admin account registered successfully!", "success");

        submitBtn.innerHTML = '<i class="fas fa-check"></i> Registered!';
        setTimeout(() => {
            window.location.href = "admin-reports.html";
        }, 1000);
    } catch (err) {
        submitBtn.disabled = false;
        submitBtn.innerHTML = '<i class="fas fa-shield-halved"></i> Create Admin Account';
        showNotice(err.message || "Admin registration failed. Please verify the authorized code.", "error");
    }
});