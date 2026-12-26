-- Proofreads a selection or paragraph with proofread-popup, or without asking with
-- `proofread --auto`. Needs Neovim 0.11.
--
-- The Home Manager option programs.proofread.neovim.enable sets this up. Otherwise
-- save this file as ~/.config/nvim/lua/proofread.lua and add to your init.lua:
--
--   require("proofread").setup()
local M = {}

local defaults = {
  -- Visual mode: the selection. Normal mode: the paragraph. Set to false for none.
  keys = { popup = "<leader>p", auto = "<leader>P" },
}

local active_job = false

--- Return 0-based (start_row, start_col, end_row, end_col) for current visual selection.
--- Uses Neovim's native getregionpos() to handle UTF-8 multibyte, combining marks, and
--- `selection=exclusive` accurately for both charwise (`v`) and linewise (`V`).
function M._visual_range(buf, mode, pos_v, pos_dot)
  local regions = vim.fn.getregionpos(pos_v, pos_dot, {
    type = mode,
    exclusive = vim.o.selection == "exclusive",
  })
  if not regions or #regions == 0 then
    return nil
  end
  local first_pos = regions[1][1]
  local last_pos = regions[#regions][2]
  local sr, sc = first_pos[2] - 1, first_pos[3] - 1
  local er, ec = last_pos[2] - 1, last_pos[3] - 1

  local first_line = vim.api.nvim_buf_get_lines(buf, sr, sr + 1, false)[1] or ""
  local last_line = vim.api.nvim_buf_get_lines(buf, er, er + 1, false)[1] or ""

  if mode == "V" then
    return sr, 0, er, #last_line
  end

  -- getregionpos() returns inclusive 1-based byte column of the last byte of the final
  -- selected character (already handling combining marks & exclusive mode).
  sc = math.max(0, math.min(sc, #first_line))
  ec = math.max(0, math.min(ec + 1, #last_line))
  return sr, sc, er, ec
end

--- Return 0-based (start_row, start_col, end_row, end_col) for the contiguous
--- non-blank paragraph around the cursor in Normal mode.
function M._paragraph_range(buf, cursor_row_0)
  local line_count = vim.api.nvim_buf_line_count(buf)
  local lines = vim.api.nvim_buf_get_lines(buf, 0, line_count, false)
  local function is_blank(idx0)
    local l = lines[idx0 + 1]
    return not l or l:match("^%s*$") ~= nil
  end
  if is_blank(cursor_row_0) then
    return nil
  end
  local sr = cursor_row_0
  while sr > 0 and not is_blank(sr - 1) do
    sr = sr - 1
  end
  local er = cursor_row_0
  while er + 1 < line_count and not is_blank(er + 1) do
    er = er + 1
  end
  return sr, 0, er, #(lines[er + 1] or "")
end

local function run_on_range(buf, sr, sc, er, ec, cmd, title)
  if active_job then
    vim.notify("Schreibprüfung läuft bereits.", vim.log.levels.INFO, { title = title })
    return
  end
  if not vim.bo[buf].modifiable or vim.bo[buf].readonly then
    vim.notify("Buffer ist schreibgeschützt.", vim.log.levels.WARN, { title = title })
    return
  end
  if vim.fn.executable(cmd[1]) ~= 1 then
    vim.notify(("'%s' nicht im PATH gefunden."):format(cmd[1]), vim.log.levels.ERROR, { title = title })
    return
  end

  local chunk = vim.api.nvim_buf_get_text(buf, sr, sc, er, ec, {})
  local text = table.concat(chunk, "\n")
  if text:match("^%s*$") then
    vim.notify("Kein Text zum Prüfen ausgewählt.", vim.log.levels.INFO, { title = title })
    return
  end

  local tick = vim.api.nvim_buf_get_changedtick(buf)
  active_job = true

  local ok, spawn_err = pcall(vim.system, cmd, { stdin = text, text = true }, function(res)
    vim.schedule(function()
      active_job = false
      -- proofread-popup: 3 means "leave the text as it is". GTK may have written
      -- harmless warnings to stderr, so only look there after a real failure.
      if res.code == 3 then
        return
      end
      if res.code ~= 0 then
        local reason = vim.trim(res.stderr or "")
        if reason == "" then
          reason = ("Schreibprüfung fehlgeschlagen (Code %d)."):format(res.code)
        end
        vim.notify(reason, vim.log.levels.ERROR, { title = title })
        return
      end
      local out = res.stdout or ""
      if out == "" or out == text then
        return
      end
      if not vim.api.nvim_buf_is_valid(buf) or not vim.bo[buf].modifiable then
        return
      end
      if vim.api.nvim_buf_get_changedtick(buf) ~= tick then
        vim.notify(
          "Buffer wurde während der Prüfung verändert — Änderung nicht angewendet.",
          vim.log.levels.WARN,
          { title = title }
        )
        return
      end
      local replacement = vim.split(out, "\n", { plain = true })
      vim.api.nvim_buf_set_text(buf, sr, sc, er, ec, replacement)
    end)
  end)

  if not ok then
    active_job = false
    vim.notify(("Start fehlgeschlagen: %s"):format(tostring(spawn_err)), vim.log.levels.ERROR, { title = title })
  end
end

function M.proofread_visual(opts)
  opts = opts or {}
  local mode = vim.fn.mode()
  if mode ~= "v" and mode ~= "V" then
    vim.notify(
      "Block-Visual-Mode wird nicht unterstützt — bitte v oder V nutzen.",
      vim.log.levels.WARN,
      { title = "Proofread" }
    )
    return
  end
  local buf = vim.api.nvim_get_current_buf()
  local sr, sc, er, ec = M._visual_range(buf, mode, vim.fn.getpos("v"), vim.fn.getpos("."))
  -- Leave visual mode synchronously without draining queued typeahead keys.
  vim.cmd.normal({ args = { vim.keycode("<Esc>") }, bang = true })
  if not sr then
    return
  end
  local cmd = opts.auto and { "proofread", "--auto" } or { "proofread-popup" }
  run_on_range(buf, sr, sc, er, ec, cmd, opts.auto and "Proofread (auto)" or "Proofread")
end

function M.proofread_paragraph(opts)
  opts = opts or {}
  local buf = vim.api.nvim_get_current_buf()
  local row0 = vim.api.nvim_win_get_cursor(0)[1] - 1
  local sr, sc, er, ec = M._paragraph_range(buf, row0)
  if not sr then
    vim.notify("Cursor steht auf einer leeren Zeile.", vim.log.levels.INFO, { title = "Proofread" })
    return
  end
  local cmd = opts.auto and { "proofread", "--auto" } or { "proofread-popup" }
  run_on_range(buf, sr, sc, er, ec, cmd, opts.auto and "Proofread (auto)" or "Proofread")
end

--- Set the keymaps. Keys that are already in use stay as they are.
function M.setup(opts)
  local keys = vim.tbl_extend("force", defaults.keys, (opts or {}).keys or {})
  local function map(mode, key, auto, run, desc)
    if key and vim.fn.maparg(key, mode) == "" then
      vim.keymap.set(mode, key, function()
        run({ auto = auto })
      end, { desc = desc })
    end
  end
  map("x", keys.popup, false, M.proofread_visual, "Proofread selection")
  map("n", keys.popup, false, M.proofread_paragraph, "Proofread paragraph")
  map("x", keys.auto, true, M.proofread_visual, "Proofread selection (auto)")
  map("n", keys.auto, true, M.proofread_paragraph, "Proofread paragraph (auto)")
end

return M
