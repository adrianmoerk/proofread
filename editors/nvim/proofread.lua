-- Proofreads a selection or paragraph. Needs Neovim 0.11.
--
--   :Proofread        reviews the changes in the popup (proofread-popup)
--   :ProofreadQuick   applies the safe corrections without asking (proofread --auto)
--   :ProofreadInline  reviews them right in the buffer, without a window (proofread --json)
--
-- Each takes the visual selection, a range of lines, or else the paragraph.
--
-- The Home Manager option programs.proofread.neovim.enable sets this up. Otherwise
-- save this file as ~/.config/nvim/lua/proofread.lua and add to your init.lua:
--
--   require("proofread").setup()
local M = {}

local defaults = {
  -- Visual mode: the selection. Normal mode: the paragraph. Set to false for none.
  keys = { popup = "<leader>p", auto = "<leader>P", inline = false },
}

local active_job = false
local namespace = vim.api.nvim_create_namespace("proofread")
-- Follows the changes when the buffer is edited during an inline review. Draws nothing.
local positions = vim.api.nvim_create_namespace("proofread.positions")
local reviews = {} -- by buffer

--- Keep a correction that has no place in the buffer any more.
local function save_to_register(text, reason, title)
  vim.fn.setreg("p", text, "c")
  vim.notify(('%s; corrected text saved to register "p"'):format(reason), vim.log.levels.WARN, { title = title })
end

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

--- Replace the checked text with the corrected one.
local function replace(job, out)
  local buf = job.buf
  if out == "" or out == job.text then
    return
  end
  if not vim.api.nvim_buf_is_loaded(buf) then
    save_to_register(out, "Buffer closed", job.title)
  elseif not vim.bo[buf].modifiable then
    save_to_register(out, "Buffer not modifiable", job.title)
  elseif vim.api.nvim_buf_get_changedtick(buf) ~= job.tick then
    save_to_register(out, "Buffer changed", job.title)
  else
    vim.api.nvim_buf_set_text(buf, job.sr, job.sc, job.er, job.ec, vim.split(out, "\n", { plain = true }))
  end
end

-- ------------------------------------------------------------- inline review

local function set_highlights()
  for name, link in pairs({
    ProofreadDelete = "DiffDelete",
    ProofreadAdd = "DiffAdd",
    ProofreadOff = "Comment",
    ProofreadCurrent = "IncSearch",
    ProofreadHint = "Comment",
  }) do
    vim.api.nvim_set_hl(0, name, { link = link, default = true })
  end
end

--- Where a change is by now: 0-based (start_row, start_col, end_row, end_col).
local function change_range(buf, change)
  local mark = vim.api.nvim_buf_get_extmark_by_id(buf, positions, change.mark, { details = true })
  if not mark[1] then
    return nil
  end
  local sr, sc, er, ec = mark[1], mark[2], mark[3].end_row, mark[3].end_col
  if er < sr or (er == sr and ec < sc) then
    er, ec = sr, sc -- an insertion, after an edit right in front of it
  end
  return sr, sc, er, ec
end

local function visible(text)
  return (text:gsub("\n", "↵"))
end

local function draw(buf)
  local review = reviews[buf]
  vim.api.nvim_buf_clear_namespace(buf, namespace, 0, -1)
  local enabled = 0
  for index, change in ipairs(review.changes) do
    local sr, sc, er, ec = change_range(buf, change)
    if sr then
      enabled = enabled + (change.enabled and 1 or 0)
      local current = index == review.current
      if sr ~= er or sc ~= ec then
        vim.api.nvim_buf_set_extmark(buf, namespace, sr, sc, {
          end_row = er,
          end_col = ec,
          hl_group = current and "ProofreadCurrent" or change.enabled and "ProofreadDelete" or "ProofreadOff",
        })
      end
      local new = change.new_text == "" and "⌫" or visible(change.new_text)
      vim.api.nvim_buf_set_extmark(buf, namespace, er, ec, {
        virt_text = {
          { change.enabled and new or ("[" .. new .. "?]"), change.enabled and "ProofreadAdd" or "ProofreadOff" },
        },
        virt_text_pos = "inline",
      })
    end
  end
  local hint = ("%d von %d Änderungen · Tab weiter · x an/aus · Enter übernehmen · q abbrechen"):format(
    enabled,
    #review.changes
  )
  local lines = { { { hint, "ProofreadHint" } } }
  if review.warning ~= "" then
    table.insert(lines, 1, { { review.warning, "WarningMsg" } })
  end
  local last = vim.api.nvim_buf_get_extmark_by_id(buf, positions, review.last, {})
  vim.api.nvim_buf_set_extmark(buf, namespace, last[1] or 0, 0, { virt_lines = lines })
end

local function select_change(buf, step)
  local review = reviews[buf]
  review.current = (review.current - 1 + step) % #review.changes + 1
  local row, col = change_range(buf, review.changes[review.current])
  if row and vim.api.nvim_get_current_buf() == buf then
    vim.api.nvim_win_set_cursor(0, { row + 1, col })
  end
  draw(buf)
end

--- End the review and give back the keys.
local function finish_review(buf)
  local review = reviews[buf]
  reviews[buf] = nil
  if not review or not vim.api.nvim_buf_is_loaded(buf) then
    return
  end
  vim.api.nvim_buf_clear_namespace(buf, namespace, 0, -1)
  vim.api.nvim_buf_clear_namespace(buf, positions, 0, -1)
  vim.api.nvim_buf_call(buf, function()
    for key, old in pairs(review.keys) do
      pcall(vim.keymap.del, "n", key, { buffer = buf })
      if old.buffer == 1 then
        vim.fn.mapset("n", false, old)
      end
    end
  end)
end

local function apply_review(buf)
  local review = reviews[buf]
  if not vim.bo[buf].modifiable then
    vim.notify("Buffer ist schreibgeschützt.", vim.log.levels.WARN, { title = review.title })
    return
  end
  -- First find all of them, because every replacement moves the others.
  local edits, skipped = {}, 0
  for _, change in ipairs(review.changes) do
    if change.enabled then
      local sr, sc, er, ec = change_range(buf, change)
      local text = sr and table.concat(vim.api.nvim_buf_get_text(buf, sr, sc, er, ec, {}), "\n")
      if text == change.orig_text then
        table.insert(edits, { sr, sc, er, ec, vim.split(change.new_text, "\n", { plain = true }) })
      else
        skipped = skipped + 1
      end
    end
  end
  finish_review(buf)
  for index = #edits, 1, -1 do
    vim.api.nvim_buf_set_text(buf, unpack(edits[index]))
  end
  if skipped > 0 then
    vim.notify(
      ("%d Änderungen ausgelassen, weil der Text dort inzwischen anders ist."):format(skipped),
      vim.log.levels.WARN,
      { title = review.title }
    )
  end
end

local function start_review(job, out)
  local buf, title = job.buf, job.title
  local ok, plan = pcall(vim.json.decode, out)
  -- The offsets only fit the text that proofread saw.
  if not ok or type(plan) ~= "table" or plan.original ~= job.text or type(plan.hunks) ~= "table" then
    vim.notify("Die Antwort von proofread passt nicht zum Text.", vim.log.levels.ERROR, { title = title })
    return
  end
  if #plan.hunks == 0 then
    vim.notify("Alles korrekt, nichts zu ändern.", vim.log.levels.INFO, { title = title })
    return
  end
  if not vim.api.nvim_buf_is_loaded(buf) or vim.api.nvim_buf_get_changedtick(buf) ~= job.tick then
    if plan.result == job.text then
      vim.notify("Buffer wurde während der Prüfung verändert.", vim.log.levels.WARN, { title = title })
    else
      save_to_register(plan.result, "Buffer changed", title)
    end
    return
  end

  finish_review(buf)
  set_highlights()
  --- From an offset in characters to a 0-based position in the buffer.
  local function position(offset)
    local before = job.text:sub(1, vim.str_byteindex(job.text, "utf-32", offset, false))
    local line = before:match("[^\n]*$")
    local _, breaks = before:gsub("\n", "")
    return job.sr + breaks, #line + (breaks == 0 and job.sc or 0)
  end
  local warning = type(plan.warning) == "string" and plan.warning or ""
  local review = { title = title, warning = warning, changes = {}, current = 1, keys = {} }
  for _, hunk in ipairs(plan.hunks) do
    local sr, sc = position(hunk.orig_start)
    local er, ec = position(hunk.orig_end)
    table.insert(review.changes, {
      mark = vim.api.nvim_buf_set_extmark(buf, positions, sr, sc, { end_row = er, end_col = ec }),
      orig_text = hunk.orig_text,
      new_text = hunk.new_text,
      enabled = hunk.enabled,
    })
  end
  review.last = vim.api.nvim_buf_set_extmark(buf, positions, job.er, 0, {})
  reviews[buf] = review

  local function map(key, run, desc)
    vim.api.nvim_buf_call(buf, function()
      review.keys[key] = vim.fn.maparg(key, "n", false, true)
    end)
    vim.keymap.set("n", key, run, { buffer = buf, nowait = true, desc = "Proofread: " .. desc })
  end
  map("<Tab>", function()
    select_change(buf, 1)
  end, "next change")
  map("<S-Tab>", function()
    select_change(buf, -1)
  end, "previous change")
  map("x", function()
    local change = review.changes[review.current]
    change.enabled = not change.enabled
    draw(buf)
  end, "switch the change on or off")
  map("<CR>", function()
    apply_review(buf)
  end, "apply")
  for _, key in ipairs({ "q", "<Esc>" }) do
    map(key, function()
      finish_review(buf)
    end, "cancel")
  end
  select_change(buf, 0)
end

-- --------------------------------------------------------------------- jobs

local kinds = {
  popup = { cmd = { "proofread-popup" }, title = "Proofread", done = replace },
  auto = { cmd = { "proofread", "--auto" }, title = "Proofread (auto)", done = replace },
  inline = { cmd = { "proofread", "--json" }, title = "Proofread (inline)", done = start_review },
}

local function run_on_range(buf, sr, sc, er, ec, kind)
  local cmd, title = kind.cmd, kind.title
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

  local job = { buf = buf, sr = sr, sc = sc, er = er, ec = ec, text = text, title = title }
  job.tick = vim.api.nvim_buf_get_changedtick(buf)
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
      kind.done(job, res.stdout or "")
    end)
  end)

  if not ok then
    active_job = false
    vim.notify(("Start fehlgeschlagen: %s"):format(tostring(spawn_err)), vim.log.levels.ERROR, { title = title })
  end
end

local function kind_of(opts)
  return kinds[opts.inline and "inline" or opts.auto and "auto" or "popup"]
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
  run_on_range(buf, sr, sc, er, ec, kind_of(opts))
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
  run_on_range(buf, sr, sc, er, ec, kind_of(opts))
end

--- What a command with a range means: the visual selection, or whole lines.
local function proofread_lines(opts, line1, line2)
  local buf = vim.api.nvim_get_current_buf()
  local first, last = vim.fn.getpos("'<"), vim.fn.getpos("'>")
  -- Commands only get the lines. If they are those of the selection, take exactly that.
  if vim.fn.visualmode() == "v" and first[2] == line1 and last[2] == line2 then
    local sr, sc, er, ec = M._visual_range(buf, "v", first, last)
    if sr then
      run_on_range(buf, sr, sc, er, ec, kind_of(opts))
      return
    end
  end
  local text = vim.api.nvim_buf_get_lines(buf, line2 - 1, line2, false)[1] or ""
  run_on_range(buf, line1 - 1, 0, line2 - 1, #text, kind_of(opts))
end

local function create_commands()
  for name, command in pairs({
    Proofread = { {}, "Proofread the selection or paragraph in the popup" },
    ProofreadQuick = { { auto = true }, "Apply the safe corrections without asking" },
    ProofreadInline = { { inline = true }, "Review the corrections in the buffer" },
  }) do
    vim.api.nvim_create_user_command(name, function(call)
      if call.range > 0 then
        proofread_lines(command[1], call.line1, call.line2)
      else
        M.proofread_paragraph(command[1])
      end
    end, { range = true, desc = command[2] })
  end
end

--- Create the commands and keymaps. Keys that are already in use stay as they are.
function M.setup(opts)
  create_commands()
  local keys = vim.tbl_extend("force", defaults.keys, (opts or {}).keys or {})
  local skipped = {}
  local function map(mode, key, how, run, desc)
    if not key then
      return
    end
    local old = vim.fn.maparg(key, mode, false, true)
    if next(old) and not vim.startswith(old.desc or "", "Proofread ") then
      table.insert(skipped, ("%s (%s)"):format(key, mode == "x" and "Visual" or "Normal"))
      return
    end
    vim.keymap.set(mode, key, function()
      run(how)
    end, { desc = desc })
  end
  for _, entry in ipairs({
    { keys.popup, {}, "" },
    { keys.auto, { auto = true }, " (auto)" },
    { keys.inline, { inline = true }, " (inline)" },
  }) do
    map("x", entry[1], entry[2], M.proofread_visual, "Proofread selection" .. entry[3])
    map("n", entry[1], entry[2], M.proofread_paragraph, "Proofread paragraph" .. entry[3])
  end
  if #skipped > 0 then
    vim.notify(
      ("Schon belegt und deshalb nicht geändert: %s. Die Befehle :Proofread, :ProofreadQuick und "):format(
        table.concat(skipped, ", ")
      ) .. ":ProofreadInline gehen trotzdem.",
      vim.log.levels.WARN,
      { title = "Proofread" }
    )
  end
end

return M
