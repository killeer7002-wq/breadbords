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
