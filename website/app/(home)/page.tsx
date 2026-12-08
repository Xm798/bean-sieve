import Link from 'next/link';
import type { Metadata } from 'next';
import { ArrowRight, FileSearch, GitCompareArrows, Layers, ListPlus } from 'lucide-react';
import type { ReactNode } from 'react';
import { Logo } from '@/components/logo';
import siteData from '@/generated/providers.json';
import { repoUrl } from '@/lib/shared';

export const metadata: Metadata = {
  title: { absolute: 'Bean-Sieve：账单解析与 Beancount 双向对账' },
};

const providerCount = siteData.providers.length;

const highlightClass =
  'box-decoration-clone bg-transparent bg-[linear-gradient(to_top,color-mix(in_oklab,var(--color-fd-primary)_20%,transparent)_42%,transparent_42%)] px-0.5 text-fd-foreground dark:bg-[linear-gradient(to_top,color-mix(in_oklab,var(--color-fd-primary)_25%,transparent)_42%,transparent_42%)]';

const features: { icon: ReactNode; title: string; body: string }[] = [
  {
    icon: <FileSearch />,
    title: '账单解析',
    body: `支持 ${providerCount} 个数据源，自动识别 CSV、XLSX、EML、PDF 账单，可单独导出表格或在 Python 中调用。`,
  },
  {
    icon: <Layers />,
    title: '多源去重',
    body: '同时处理多份账单，自动去掉绑卡消费的跨账单重复与重叠账单的重复交易。',
  },
  {
    icon: <GitCompareArrows />,
    title: '双向对账',
    body: '与已有账本比对，跳过已记交易，同时查出账本漏记、多余分录与卡号差异。',
  },
  {
    icon: <ListPlus />,
    title: '规则补录',
    body: '只为缺失交易生成待审分录，按规则映射对方账户，自动拆分手续费与返利。',
  },
];

export default function HomePage() {
  return (
    <main className="relative flex flex-1 flex-col overflow-hidden">
      <div
        aria-hidden="true"
        className="pointer-events-none absolute inset-x-0 -top-40 h-[480px] bg-[radial-gradient(ellipse_at_top,var(--color-fd-primary)_0%,transparent_65%)] opacity-15 dark:opacity-25"
      />

      <section className="relative mx-auto flex w-full max-w-5xl flex-col items-center px-6 pt-20 pb-14 text-center md:pt-28">
        <Logo className="mb-6 size-14 text-fd-primary" />
        <h1 className="text-4xl font-semibold tracking-tight md:text-6xl">
          账单解析与双向对账
        </h1>
        <p className="mt-5 max-w-2xl text-base leading-relaxed text-fd-muted-foreground md:text-lg">
          解析各家支付与银行账单，可单独导出 CSV/XLSX；也能
          <mark className={highlightClass}>多账单自动去重</mark>
          、与已有 Beancount 账本双向核对，让对账
          <mark className={highlightClass}>不再靠肉眼逐笔比对</mark>
          。
        </p>
        <div className="mt-8 flex flex-wrap justify-center gap-3">
          <Link
            href="/docs/quick-start"
            className="inline-flex items-center gap-2 rounded-full bg-fd-primary px-5 py-2.5 text-sm font-medium text-fd-primary-foreground transition-opacity hover:opacity-90"
          >
            快速开始
            <ArrowRight className="size-4" />
          </Link>
          <Link
            href="/docs/installation"
            className="inline-flex items-center rounded-full border bg-fd-background px-5 py-2.5 text-sm font-medium transition-colors hover:bg-fd-accent"
          >
            安装
          </Link>
          <a
            href={repoUrl}
            className="inline-flex items-center rounded-full border bg-fd-background px-5 py-2.5 text-sm font-medium transition-colors hover:bg-fd-accent"
          >
            GitHub
          </a>
        </div>

        <div className="mt-12 w-full max-w-2xl overflow-hidden rounded-xl border bg-fd-card text-left shadow-lg">
          <div className="flex items-center gap-1.5 border-b px-4 py-2.5">
            <span className="size-2.5 rounded-full bg-fd-muted-foreground/30" />
            <span className="size-2.5 rounded-full bg-fd-muted-foreground/30" />
            <span className="size-2.5 rounded-full bg-fd-muted-foreground/30" />
          </div>
          <pre className="overflow-x-auto p-4 font-mono text-[13px] leading-relaxed">
            <code>
              <span className="text-fd-muted-foreground"># 安装</span>
              {'\n'}
              <span className="text-fd-primary">$</span> uv tool install beancount-sieve
              {'\n\n'}
              <span className="text-fd-muted-foreground"># 多份账单与已有账本一起对账</span>
              {'\n'}
              <span className="text-fd-primary">$</span> bean-sieve reconcile alipay.csv wechat.xlsx cmb.pdf -l books/ -o pending.bean
              {'\n\n'}
              <span className="text-fd-muted-foreground"># 或单独解析账单，导出为统一表格</span>
              {'\n'}
              <span className="text-fd-primary">$</span> bean-sieve export alipay.csv wechat.xlsx cmb.pdf -f xlsx
            </code>
          </pre>
        </div>
      </section>

      <section className="relative mx-auto grid w-full max-w-5xl gap-4 px-6 pb-24 sm:grid-cols-2 lg:grid-cols-4">
        {features.map((f) => (
          <div key={f.title} className="rounded-xl border bg-fd-card p-5 transition-colors hover:border-fd-primary/50">
            <div className="mb-3 inline-flex rounded-lg bg-fd-primary/10 p-2 text-fd-primary [&_svg]:size-5">
              {f.icon}
            </div>
            <h2 className="mb-1.5 font-semibold">{f.title}</h2>
            <p className="text-sm leading-relaxed text-fd-muted-foreground">{f.body}</p>
          </div>
        ))}
      </section>
    </main>
  );
}
