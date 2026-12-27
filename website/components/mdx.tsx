import defaultMdxComponents from 'fumadocs-ui/mdx';
import { Step, Steps } from 'fumadocs-ui/components/steps';
import { Tab, Tabs } from 'fumadocs-ui/components/tabs';
import { MacOS, SecurityPlugin, Windows } from '@/components/platforms';
import { ProviderFacts, ProviderList } from '@/components/provider-facts';
import type { MDXComponents } from 'mdx/types';

export function getMDXComponents(components?: MDXComponents) {
  return {
    ...defaultMdxComponents,
    MacOS,
    ProviderFacts,
    ProviderList,
    SecurityPlugin,
    Step,
    Steps,
    Tab,
    Tabs,
    Windows,
    ...components,
  } satisfies MDXComponents;
}

export const useMDXComponents = getMDXComponents;

declare global {
  type MDXProvidedComponents = ReturnType<typeof getMDXComponents>;
}
