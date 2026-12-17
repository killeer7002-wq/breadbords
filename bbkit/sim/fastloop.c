/* Внутренний цикл движка симуляции (engine.py). Собирается сам при первом запуске командой
   cc -O3 -shared -fPIC; если компилятора нет, движок считает тем же алгоритмом на numpy.

   Делает шаги x' = M·[x; d·act] + u, пока все кусочно-линейные приборы остаются на своих участках
   (lo < y < hi, y = W·x' + w0). Возвращает число сделанных шагов; шаг, на котором прибор сменил
   участок, не засчитывается: в yout остаются y этого шага, Python выбирает новые участки (матрицы
   кэшированы) и вызывает снова. force_first — принять первый шаг как есть (если участки «дрожат»). */
#include <string.h>

int run_block(int n, int nd, int ndev,
              const double *M, const double *u, const double *W, const double *w0,
              const double *lo, const double *hi,
              double *x, const double *noise, const double *act,
              int steps, const long *rec, int nrec, double *out, int every, long k0,
              double *z, double *xn, double *yout, int force_first,
              const double *bp, signed char *seg)
{
    const int nz = n + nd;
    for (int k = 0; k < steps; k++) {
        memcpy(z, x, sizeof(double) * n);
        if (noise) {
            const double *row = noise + (long)k * nd;
            for (int j = 0; j < nd; j++) z[n + j] = row[j] * act[j];
        } else {
            for (int j = 0; j < nd; j++) z[n + j] = 0.0;
        }
        for (int i = 0; i < n; i++) {
            const double *Mi = M + (long)i * nz;
            double s = u[i];
            for (int j = 0; j < nz; j++) s += Mi[j] * z[j];
            xn[i] = s;
        }
        int bad = 0;
        for (int d = 0; d < ndev; d++) {
            const double *Wd = W + (long)d * n;
            double y = w0[d];
            for (int j = 0; j < n; j++) y += Wd[j] * xn[j];
            yout[d] = y;
            if (y < lo[d] || y > hi[d]) bad = 1;
        }
        if (bad && !(force_first && k == 0)) {
            for (int d = 0; d < ndev; d++)   /* новые участки: число точек излома ниже y */
                seg[d] = (signed char)((yout[d] > bp[2 * d]) + (yout[d] > bp[2 * d + 1]));
            return k;
        }
        memcpy(x, xn, sizeof(double) * n);
        long kk = k0 + k;
        if (out && kk % every == 0) {
            double *o = out + (kk / every) * nrec;
            for (int r = 0; r < nrec; r++) o[r] = x[rec[r]];
        }
    }
    return steps;
}

#include <stdint.h>

/* Генератор: xoshiro256** и нормальные числа методом зиккурата (Marsaglia, Tsang 2000; номер слоя и
   значение — из разных битов одного 64-битного числа, как советует Doornik 2005). */
#include <math.h>
static inline uint64_t rotl(const uint64_t x, int k) { return (x << k) | (x >> (64 - k)); }
static inline uint64_t xo_next(uint64_t *s)
{
    const uint64_t r = rotl(s[1] * 5, 7) * 9, t = s[1] << 17;
    s[2] ^= s[0]; s[3] ^= s[1]; s[1] ^= s[2]; s[0] ^= s[3]; s[2] ^= t; s[3] = rotl(s[3], 45);
    return r;
}
static inline double xo_uni(uint64_t *s) { return ((double)(xo_next(s) >> 11) + 0.5) * 0x1.0p-53; }
static uint32_t zkn[128];
static double zwn[128], zfn[128];
static int zig_ready = 0;
static void zig_init(void)
{
    const double m1 = 2147483648.0, vn = 9.91256303526217e-3;
    double dn = 3.442619855899, tn = dn;
    const double q = vn / exp(-0.5 * dn * dn);
    zkn[0] = (uint32_t)((dn / q) * m1); zkn[1] = 0;
    zwn[0] = q / m1; zwn[127] = dn / m1;
    zfn[0] = 1.0; zfn[127] = exp(-0.5 * dn * dn);
    for (int i = 126; i >= 1; i--) {
        dn = sqrt(-2.0 * log(vn / dn + exp(-0.5 * dn * dn)));
        zkn[i + 1] = (uint32_t)((dn / tn) * m1);
        tn = dn;
        zfn[i] = exp(-0.5 * dn * dn);
        zwn[i] = dn / m1;
    }
    zig_ready = 1;
}
static double gauss(uint64_t *s)
{
    for (;;) {
        const uint64_t r = xo_next(s);
        const int32_t hz = (int32_t)(uint32_t)(r >> 32);
        const int iz = (int)(r & 127);
        const uint32_t ahz = hz < 0 ? (uint32_t)(-(int64_t)hz) : (uint32_t)hz;
        const double x = hz * zwn[iz];
        if (ahz < zkn[iz]) return x;
        if (iz == 0) {                       /* хвост за |x| > r */
            const double rr = 3.442619855899;
            double xt, yt;
            do { xt = -log(xo_uni(s)) / rr; yt = -log(xo_uni(s)); } while (yt + yt < xt * xt);
            return hz > 0 ? rr + xt : -rr - xt;
        }
        if (zfn[iz] + xo_uni(s) * (zfn[iz - 1] - zfn[iz]) < exp(-0.5 * x * x)) return x;
    }
}

/* Для проверки генератора из Python: n нормальных чисел. */
void gauss_fill(uint64_t *s, double *out, long n)
{
    if (!zig_ready) zig_init();
    for (long i = 0; i < n; i++) out[i] = gauss(s);
}

static uint32_t seg_hash(const signed char *seg, int ndev)
{
    uint32_t h = 2166136261u;
    for (int d = 0; d < ndev; d++) { h ^= (uint8_t)seg[d]; h *= 16777619u; }
    return h;
}

/* u = Ms·s + m0 набора c и U = [W·u + w0; u[S]] — когда источники изменились (ver[c] != sver). */
static void calc_u(int n, int ndev, int ns, const long *S, const double *W, const double *w0,
                   int nsrc, const double *src, int c, const uintptr_t *pMs, const uintptr_t *pm0,
                   const uintptr_t *pu, const uintptr_t *pU, long *ver, long sver)
{
    const double *Ms = (const double *)pMs[c], *m0 = (const double *)pm0[c];
    double *u = (double *)pu[c], *U = (double *)pU[c];
    for (int i = 0; i < n; i++) {
        const double *Mi = Ms + (long)i * nsrc;
        double s = m0[i];
        for (int j = 0; j < nsrc; j++) s += Mi[j] * src[j];
        u[i] = s;
    }
    for (int d = 0; d < ndev; d++) {
        const double *Wd = W + (long)d * n;
        double s = w0[d];
        for (int j = 0; j < n; j++) s += Wd[j] * u[j];
        U[d] = s;
    }
    for (int i = 0; i < ns; i++) U[ndev + i] = u[S[i]];
    ver[c] = sver;
}

/* Шаги в приведённой форме (см. Engine.__init__): правая часть rhs = Cm/dt·x[S] +
   Bd·(шум·act) только в узлах Tn (разреженно: CT, BT), затем q = U + Q·rhs (Q по столбцам), где первые ndev строк —
   входы приборов y, остальные ns — новые напряжения узлов с ёмкостями. Полные напряжения
   x = u + G·rhs считаются только для записи (rec) и при выходе. Указатели таблицы: Q, U, G, u, lo, hi,
   act, Ms, m0; u и U пересчитываются здесь же, если источники изменились (ver). Нужный набор ищется в
   хэш-таблице; если его нет (или участки «дрожат» — больше 16 переключений на шаге), возврат в Python,
   который построит набор. stamp — отметки последнего использования (Python вытесняет старые наборы). */
int run_block3(int n, int nd, int ndev,
               int ns, int nt, const long *S,
               int nct, const int *ctr, const int *ctc, const double *ctv,
               int nbt, const int *btr, const int *btc, const double *btv,
               double *x, const double *noise,
               int steps, const long *rec, int nrec, double *out, int every, long k0,
               double *rhs, double *rhs_last, double *q, double *xs,
               int force_first, const double *bp, signed char *seg, const signed char *keys,
               const uintptr_t *pQ, const uintptr_t *pU, const uintptr_t *pG, const uintptr_t *pu,
               const uintptr_t *plo, const uintptr_t *phi, const uintptr_t *pact,
               const uintptr_t *pMs, const uintptr_t *pm0, int *cur,
               const double *W, const double *w0, int nsrc, const double *src, long sver,
               long *ver, const int *htab, int hmask, long *stamp, long tick,
               int nw, const int *wk, const double *wsig, uint64_t *rs, double *eta, int *pending)
{
    if (!zig_ready) zig_init();
    int retry = 0;
    const int nq = ndev + ns;
    int c = *cur;
    if (ver[c] != sver) calc_u(n, ndev, ns, S, W, w0, nsrc, src, c, pMs, pm0, pu, pU, ver, sver);
    stamp[c] = tick;
    const double *Q = (const double *)pQ[c], *U = (const double *)pU[c];
    const double *lo = (const double *)plo[c], *hi = (const double *)phi[c], *act = (const double *)pact[c];
    const double *Gl = 0, *ul = 0;       /* набор последнего принятого шага */
    for (int i = 0; i < ns; i++) xs[i] = x[S[i]];
    int sw = 0, k = 0;
    for (; k < steps; k++) {
        for (int t = 0; t < nt; t++) rhs[t] = 0.0;
        for (int e = 0; e < nct; e++) rhs[ctr[e]] += ctv[e] * xs[ctc[e]];
        if (noise) {
            /* шум шага: белые приводы — здесь (зиккурат), остальные (телеграфный, 1/f, синус) — из пачки
               Python; при повторе шага (сменился участок) — те же значения */
            if (!retry) {
                if (*pending) *pending = 0;
                else {
                    const double *row = noise + (long)k * nd;
                    memcpy(eta, row, sizeof(double) * nd);
                    for (int i = 0; i < nw; i++) eta[wk[i]] = wsig[i] * gauss(rs);
                }
            }
            for (int e = 0; e < nbt; e++) rhs[btr[e]] += btv[e] * eta[btc[e]] * act[btc[e]];
        }
        retry = 0;
        int bad = 0;
        memcpy(q, U, sizeof(double) * nq);
        for (int j = 0; j < nt; j++) {          /* Q хранится по столбцам: q += Q[:, j]·rhs[j] */
            const double r = rhs[j];
            if (r == 0.0) continue;
            const double *Qj = Q + (long)j * nq;
            for (int i = 0; i < nq; i++) q[i] += Qj[i] * r;
        }
        for (int d = 0; d < ndev; d++)
            if (q[d] < lo[d] || q[d] > hi[d]) bad = 1;
        if (bad && !(force_first && k == 0 && sw == 0)) {
            for (int d = 0; d < ndev; d++)
                seg[d] = (signed char)((q[d] > bp[2 * d]) + (q[d] > bp[2 * d + 1]));
            int f = -1;
            if (sw < 16) {
                uint32_t h = seg_hash(seg, ndev) & (uint32_t)hmask;
                for (int t; (t = htab[h]) >= 0; h = (h + 1) & (uint32_t)hmask)
                    if (memcmp(keys + (long)t * ndev, seg, ndev) == 0) { f = t; break; }
            }
            if (f < 0) { *pending = noise ? 1 : 0; break; }
            if (ver[f] != sver) calc_u(n, ndev, ns, S, W, w0, nsrc, src, f, pMs, pm0, pu, pU, ver, sver);
            c = f; sw++;
            stamp[c] = tick + k;
            Q = (const double *)pQ[c]; U = (const double *)pU[c];
            lo = (const double *)plo[c]; hi = (const double *)phi[c]; act = (const double *)pact[c];
            k--;
            retry = 1;
            continue;
        }
        sw = 0;
        for (int i = 0; i < ns; i++) xs[i] = q[ndev + i];
        Gl = (const double *)pG[c]; ul = (const double *)pu[c];
        memcpy(rhs_last, rhs, sizeof(double) * nt);
        long kk = k0 + k;
        if (out && kk % every == 0) {
            double *o = out + (kk / every) * nrec;
            for (int r = 0; r < nrec; r++) {
                const double *Gi = Gl + (long)rec[r] * nt;
                double s = ul[rec[r]];
                for (int j = 0; j < nt; j++) s += Gi[j] * rhs[j];
                o[r] = s;
            }
        }
    }
    if (Gl) {                              /* полные напряжения после последнего принятого шага */
        for (int i = 0; i < n; i++) {
            const double *Gi = Gl + (long)i * nt;
            double s = ul[i];
            for (int j = 0; j < nt; j++) s += Gi[j] * rhs_last[j];
            x[i] = s;
        }
    }
    *cur = c;
    return k;
}
