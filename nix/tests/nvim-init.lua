-- A user's config, with a mapping of their own that must survive.
vim.g.mapleader = " "
if vim.env.CONFIG == "lazy" then
  vim.opt.rtp:prepend(vim.env.LAZY)
  require("lazy").setup({
    spec = {},
    install = { missing = false },
    checker = { enabled = false },
    rocks = { enabled = false },
  })
end
vim.keymap.set("n", "<leader>p", '"+p', { desc = "mine" })
