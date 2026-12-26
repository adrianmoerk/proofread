-- Runs the real module on a buffer and records its notifications.
local failures = 0
local function report(ok, name, details)
  io.stdout:write(ok and ("ok: " .. name .. "\n") or ("FAILED: %s: %s\n"):format(name, details or ""))
  failures = failures + (ok and 0 or 1)
end

local function description(mode, key)
  return vim.fn.maparg(key, mode, false, true).desc or "none"
end
report(description("x", "<leader>p") == "Proofread selection", "the plugin is loaded", description("x", "<leader>p"))
report(description("n", "<leader>p") == "mine", "a mapping of the user stays", description("n", "<leader>p"))
report(description("x", "<leader>P") == "none", "a key can be left out", description("x", "<leader>P"))

local proofread = require("proofread")
local messages = {}
vim.notify = function(text, level)
  table.insert(messages, { text = text, level = level })
end

-- Runs `start` and waits for the popup's answer to be handled.
local function finish(start)
  messages = {}
  local finished, system = false, vim.system
  vim.system = function(cmd, opts, on_exit)
    return system(cmd, opts, function(res)
      on_exit(res)
      vim.schedule(function()
        finished = true
      end)
    end)
  end
  start()
  vim.system = system
  return vim.wait(5000, function()
    return finished
  end, 5)
end

local function buffer()
  return table.concat(vim.api.nvim_buf_get_lines(0, 0, -1, false), "\n")
end

local function check(name, code, stdout, stderr, expected_text, expected_message)
  vim.env.POPUP_CODE, vim.env.POPUP_STDOUT, vim.env.POPUP_STDERR = tostring(code), stdout, stderr
  vim.api.nvim_buf_set_lines(0, 0, -1, false, { "hallo welt" })
  vim.api.nvim_win_set_cursor(0, { 1, 0 })
  local done = finish(proofread.proofread_paragraph)
  local message = messages[1] and messages[1].text or ""
  report(
    done and buffer() == expected_text and message == expected_message and #messages <= 1,
    name,
    ("text=[%s] messages=%s"):format(buffer(), vim.inspect(messages))
  )
end

local gtk = "Gtk-WARNING **: harmless\n"
check("a correction replaces the text", 0, "Hallo Welt", gtk, "Hallo Welt", "")
check("unchanged text stays, without noise", 3, "", gtk, "hallo welt", "")
check("an error is shown and changes nothing", 1, "half an ans", "Text zu lang\n", "hallo welt", "Text zu lang")
check("a silent failure is shown too", 1, "", "", "hallo welt", "Schreibprüfung fehlgeschlagen (Code 1).")

-- Through the real key, with characters of several bytes at both ends.
vim.env.POPUP_CODE, vim.env.POPUP_STDOUT, vim.env.POPUP_STDERR = "0", "Über Öl", ""
vim.api.nvim_buf_set_lines(0, 0, -1, false, { "x über öl y" })
vim.api.nvim_win_set_cursor(0, { 1, 2 })
local done = finish(function()
  vim.api.nvim_feedkeys(vim.keycode("vee<leader>p"), "mtx", false)
end)
local input = io.open(vim.env.POPUP_INPUT):read("a")
report(
  done and buffer() == "x Über Öl y" and input == "über öl",
  "a selection is replaced exactly",
  buffer() .. "|" .. input
)

vim.cmd(failures == 0 and "qall!" or "cquit 1")
