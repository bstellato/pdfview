-- The Neovim of the demo: vimtex with pdfview as its viewer, and colors that fit the recorded terminal.
vim.opt.runtimepath:prepend(vim.env.VIMTEX)
vim.g.vimtex_view_method = 'general'
vim.g.vimtex_view_general_viewer = 'pdfview'
vim.g.vimtex_view_general_options = '--synctex-forward @line:@col:@tex @pdf'
vim.cmd('filetype plugin indent on | syntax enable')

vim.o.termguicolors, vim.o.background = true, 'dark'
vim.o.number, vim.o.cursorline, vim.o.wrap, vim.o.swapfile = true, true, false, false
vim.o.ruler, vim.o.showcmd, vim.o.showmode, vim.o.shada = false, false, false, ''
vim.o.title, vim.o.titlestring = true, 'nvim %t'
vim.o.statusline = '%#DemoMode# NORMAL %#StatusLine# %t%=%#DemoMode# %l:%L '

for group, colors in pairs({
  Normal = { fg = '#d2d4d9' }, CursorLine = { bg = '#2b3442' }, CursorLineNr = { fg = '#96b2d7', bg = '#2b3442' },
  LineNr = { fg = '#5c626e' }, StatusLine = { fg = '#a3a7b0', bg = '#20232a' },
  DemoMode = { fg = '#17191d', bg = '#96b2d7', bold = true }, MatchParen = { underline = true },
}) do
  vim.api.nvim_set_hl(0, group, colors)
end
