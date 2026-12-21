// 登录 / 注册页逻辑
const $ = (id) => document.getElementById(id);

function toast(msg, type = "") {
  const el = $("toast");
  el.textContent = msg;
  el.className = "show " + type;
  setTimeout(() => (el.className = ""), 2600);
}

let mode = "login";

function switchMode(next) {
  mode = next;
  $("tab-login").classList.toggle("active", mode === "login");
  $("tab-register").classList.toggle("active", mode === "register");
  $("submit-btn").textContent = mode === "login" ? "登 录" : "注 册并登录";

  // 标题 / 副标题 / 提示随模式切换
  const heading = $("auth-heading");
  const subtitle = $("auth-subtitle");
  const hint = $("auth-hint");
  if (heading) heading.textContent = mode === "login" ? "欢迎回来" : "创建新账号";
  if (subtitle) subtitle.textContent = mode === "login"
    ? "登录你的账号，继续今天的学习"
    : "注册一个学生账号，开启 AI 批改之旅";
  if (hint) {
    if (mode === "register") {
      hint.textContent = "用户名建议使用字母 / 数字，密码长度至少 6 位。";
      hint.className = "auth-hint";
      hint.style.display = "";
    } else {
      hint.style.display = "none";
    }
  }
  $("password").setAttribute("autocomplete", mode === "login" ? "current-password" : "new-password");
  $("password").placeholder = mode === "login" ? "请输入密码（至少 6 位）" : "设置密码（至少 6 位）";
}

$("tab-login").onclick = () => switchMode("login");
$("tab-register").onclick = () => switchMode("register");

// 显示 / 隐藏密码
const pwdToggle = $("pwd-toggle");
if (pwdToggle) {
  pwdToggle.onclick = () => {
    const input = $("password");
    const show = input.type === "password";
    input.type = show ? "text" : "password";
    input.classList.toggle("password-visible", show);
    pwdToggle.title = show ? "隐藏密码" : "显示密码";
  };
}

// 演示账号一键填入
document.querySelectorAll(".demo-chip").forEach((chip) => {
  chip.onclick = () => {
    $("username").value = chip.dataset.u || "";
    $("password").value = chip.dataset.p || "";
    if (mode !== "login") switchMode("login");
    $("username").focus();
    toast(`已填入${chip.dataset.u === "admin" ? "管理员" : "学生"}演示账号，点击登录即可`, "success");
  };
});

// 已登录直接进入主界面
if (localStorage.getItem("token")) {
  location.href = "/app";
}

$("auth-form").addEventListener("submit", async () => {
  const username = $("username").value.trim();
  const password = $("password").value;
  if (!username || !password) return toast("请输入用户名和密码", "error");

  const btn = $("submit-btn");
  const hint = $("auth-hint");
  btn.disabled = true;
  btn.textContent = "请稍候…";
  try {
    const resp = await fetch(`/api/auth/${mode}`, {
      method: "POST",
      headers: { "Content-Type": "application/json" },
      body: JSON.stringify({ username, password }),
    });
    const data = await resp.json();
    if (data.code !== 0) {
      if (hint) {
        hint.textContent = data.msg || "操作失败，请检查后重试";
        hint.className = "auth-hint error";
        hint.style.display = "";
      }
      toast(data.msg || "操作失败", "error");
      return;
    }
    localStorage.setItem("token", data.data.token);
    localStorage.setItem("user", JSON.stringify(data.data.user));
    location.href = "/app";
  } catch (e) {
    toast("网络异常，请检查服务是否启动", "error");
  } finally {
    btn.disabled = false;
    btn.textContent = mode === "login" ? "登 录" : "注 册并登录";
  }
});