"""僅在本機把 Authenticator 綁定資料轉為 QR 碼，不經外部服務或暫存檔。"""
from ._vendor.qrcodegen import QrCode


def svg(uri: str) -> str:
    """輸出可直接內嵌的 SVG。資料無法編碼時由頁面提供手動輸入。"""
    if not uri.startswith("otpauth://totp/"):
        return ""
    try:
        code = QrCode.encode_text(uri, QrCode.Ecc.MEDIUM)
    except ValueError:
        return ""

    # 四周各保留四格白邊，深色主題下也可掃描。僅輸出數值座標，不插入 URI。
    n = code.get_size()
    size = n + 8
    path = "".join(
        f"M{x + 4},{y + 4}h1v1h-1z"
        for y in range(n) for x in range(n) if code.get_module(x, y)
    )
    return (
        f'<svg xmlns="http://www.w3.org/2000/svg" viewBox="0 0 {size} {size}" width="224" height="224" '
        'role="img" aria-label="Authenticator 綁定 QR 碼" shape-rendering="crispEdges">'
        f'<rect width="{size}" height="{size}" fill="#fff"/><path d="{path}" fill="#000"/></svg>'
    )
