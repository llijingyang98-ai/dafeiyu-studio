/* Build with mingw-w64: gcc -O2 -shared -s studio_paint.c -o studio_paint.dll -lcomctl32 -lgdi32 */
#define UNICODE
#define _UNICODE
#include <windows.h>
#include <commctrl.h>
#include <stdlib.h>

typedef struct {
    HWND overlay;
    HDC image;
    HBITMAP bitmap;
    HGDIOBJ previous;
    SIZE source;
    BOOL dragging, deferred;
    WINDOWPOS last;
    UINT_PTR timer;
} Preview;

static const WCHAR property[] = L"DaFeiYu.StudioPaint";

static void clear(Preview *p) {
    if (p->overlay) DestroyWindow(p->overlay);
    if (p->image) {
        if (p->previous) SelectObject(p->image, p->previous);
        DeleteDC(p->image);
    }
    if (p->bitmap) DeleteObject(p->bitmap);
    p->overlay = NULL;
    p->image = NULL;
    p->bitmap = NULL;
    p->previous = NULL;
}

static void paint(HWND hwnd, HDC dc, Preview *p) {
    RECT r;
    GetClientRect(hwnd, &r);
    SetStretchBltMode(dc, COLORONCOLOR);
    StretchBlt(dc, 0, 0, r.right, r.bottom, p->image,
               0, 0, p->source.cx, p->source.cy, SRCCOPY);
}

static LRESULT CALLBACK overlay_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp,
                                      UINT_PTR id, DWORD_PTR data) {
    Preview *p = (Preview *)data;
    if (msg == WM_ERASEBKGND) return 1;
    if (msg == WM_PAINT) {
        PAINTSTRUCT ps;
        HDC dc = BeginPaint(hwnd, &ps);
        paint(hwnd, dc, p);
        EndPaint(hwnd, &ps);
        return 0;
    }
    if (msg == WM_PRINTCLIENT) {
        paint(hwnd, (HDC)wp, p);
        return 0;
    }
    if (msg == WM_NCHITTEST) return HTTRANSPARENT;
    return DefSubclassProc(hwnd, msg, wp, lp);
}

static BOOL capture(HWND hwnd, Preview *p) {
    if (p->overlay) return TRUE;
    RECT r;
    if (!IsWindowVisible(hwnd) || !GetClientRect(hwnd, &r) || !r.right || !r.bottom)
        return FALSE;
    HDC dc = GetDC(hwnd);
    if (!dc) return FALSE;
    p->image = CreateCompatibleDC(dc);
    p->bitmap = CreateCompatibleBitmap(dc, r.right, r.bottom);
    ReleaseDC(hwnd, dc);
    if (!p->image || !p->bitmap) goto fail;
    p->previous = SelectObject(p->image, p->bitmap);
    if (!p->previous || !PrintWindow(hwnd, p->image, PW_CLIENTONLY | 2)) goto fail;
    p->source.cx = r.right;
    p->source.cy = r.bottom;
    p->overlay = CreateWindowExW(WS_EX_NOACTIVATE, L"STATIC", NULL, WS_CHILD,
                                  0, 0, r.right, r.bottom, hwnd, NULL, NULL, NULL);
    if (!p->overlay || !SetWindowSubclass(p->overlay, overlay_proc, 1, (DWORD_PTR)p))
        goto fail;
    SetWindowPos(p->overlay, HWND_TOP, 0, 0, r.right, r.bottom, SWP_SHOWWINDOW | SWP_NOACTIVATE);
    UpdateWindow(p->overlay);
    return TRUE;
fail:
    clear(p);
    return FALSE;
}

__declspec(dllexport) BOOL hold(HWND hwnd) {
    Preview *p = (Preview *)GetProp(hwnd, property);
    return p && !p->dragging && capture(hwnd, p);
}

__declspec(dllexport) void reveal(HWND hwnd) {
    Preview *p = (Preview *)GetProp(hwnd, property);
    if (p && !p->dragging && p->overlay) {
        if (p->timer) KillTimer(hwnd, p->timer);
        p->timer = 0;
        clear(p);
        RedrawWindow(hwnd, NULL, NULL, RDW_INVALIDATE | RDW_ALLCHILDREN | RDW_UPDATENOW);
    }
}

static LRESULT CALLBACK frame_proc(HWND hwnd, UINT msg, WPARAM wp, LPARAM lp,
                                   UINT_PTR id, DWORD_PTR data) {
    Preview *p = (Preview *)data;
    if (msg == WM_SIZING && !p->dragging) {
        p->dragging = capture(hwnd, p);
    } else if (msg == WM_WINDOWPOSCHANGED && p->dragging) {
        WINDOWPOS *pos = (WINDOWPOS *)lp;
        if (!(pos->flags & SWP_NOSIZE)) {
            RECT r;
            GetClientRect(hwnd, &r);
            SetWindowPos(p->overlay, HWND_TOP, 0, 0, r.right, r.bottom, SWP_NOACTIVATE);
            RedrawWindow(p->overlay, NULL, NULL, RDW_INVALIDATE | RDW_UPDATENOW);
            p->last = *pos;
            p->deferred = TRUE;
            return 0;
        }
    } else if ((msg == WM_EXITSIZEMOVE || msg == WM_CANCELMODE) && p->dragging) {
        p->dragging = FALSE;
        if (p->deferred) {
            p->deferred = FALSE;
            SendMessage(hwnd, WM_WINDOWPOSCHANGED, 0, (LPARAM)&p->last);
        }
        /* Tk reveals after idle layout. Also release if a cancelled drag generated no Configure. */
        p->timer = SetTimer(hwnd, (UINT_PTR)p, 700, NULL);
    } else if (msg == WM_TIMER && p->timer && wp == p->timer && !p->dragging) {
        reveal(hwnd);
    } else if (msg == WM_NCDESTROY) {
        if (p->timer) KillTimer(hwnd, p->timer);
        RemoveProp(hwnd, property);
        RemoveWindowSubclass(hwnd, frame_proc, id);
        clear(p);
        free(p);
    }
    return DefSubclassProc(hwnd, msg, wp, lp);
}

__declspec(dllexport) BOOL install(HWND hwnd) {
    if (GetProp(hwnd, property)) return TRUE;
    Preview *p = calloc(1, sizeof(*p));
    if (!p) return FALSE;
    if (!SetProp(hwnd, property, (HANDLE)p) ||
        !SetWindowSubclass(hwnd, frame_proc, 1, (DWORD_PTR)p)) {
        RemoveProp(hwnd, property);
        free(p);
        return FALSE;
    }
    return TRUE;
}
