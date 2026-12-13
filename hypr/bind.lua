-- Hyprland Lua config (~/.config/hypr/bind.lua)
hl.bind(mainMod .. " + B", hl.dsp.exec_cmd("qs ipc call agents toggle"))
hl.bind(mainMod .. " + SHIFT + B", hl.dsp.exec_cmd("qs ipc call agents spawn"))
