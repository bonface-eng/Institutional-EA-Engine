# -*- mode: python ; coding: utf-8 -*-


a = Analysis(
    ['C:/Users/Gackstone_Baraka/Downloads/Institutional EA/scripts/run_bridge_server.py'],
    pathex=['C:/Users/Gackstone_Baraka/Downloads/Institutional EA'],
    binaries=[],
    datas=[('C:/Users/Gackstone_Baraka/Downloads/Institutional EA/config', 'config'), ('C:/Users/Gackstone_Baraka/Downloads/Institutional EA/mql5', 'mql5')],
    hiddenimports=['MetaTrader5', 'dotenv', 'numpy', 'requests', 'src', 'src.core', 'src.data', 'src.data.market_feed', 'src.smc', 'src.regime', 'src.risk', 'src.execution', 'src.monitoring', 'src.notifications', 'src.learning', 'src.manual_mgmt', 'src.broker_adaptation', 'companion', 'companion.database', 'companion.service', 'companion.service.api', 'companion.service.api.server', 'companion.service.mt5', 'companion.service.mt5.sync_service', 'companion.service.mt5.ea_deployer', 'companion.service.security.auth'],
    hookspath=[],
    hooksconfig={},
    runtime_hooks=[],
    excludes=[],
    noarchive=False,
    optimize=0,
)
pyz = PYZ(a.pure)

exe = EXE(
    pyz,
    a.scripts,
    a.binaries,
    a.datas,
    [],
    name='mt5_bridge_server',
    debug=False,
    bootloader_ignore_signals=False,
    strip=False,
    upx=True,
    upx_exclude=[],
    runtime_tmpdir=None,
    console=True,
    disable_windowed_traceback=False,
    argv_emulation=False,
    target_arch=None,
    codesign_identity=None,
    entitlements_file=None,
)
