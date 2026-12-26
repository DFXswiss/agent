// The links of the page follow the unique names of the organizations (06-web.md section 2.4, ADR-2813). Every link takes
// its `href` from the router's navigation context (`useHref`), and the router's history writes the name into it
// (`ui/history.ts`); a new context when a name was set, changed or removed makes each link ask again. Nothing is
// navigated, mounted anew or requested for it.
import { type ReactNode, useContext, useMemo } from 'react';
import { UNSAFE_NavigationContext as NavigationContext } from 'react-router-dom';
import { namingKey } from '../../core/org/unique-name';
import { useStore } from '../hooks/useStore';
import { useAppEnv } from './context';

export function NamedLinks({ children }: { readonly children: ReactNode }) {
  const { app } = useAppEnv();
  const navigation = useContext(NavigationContext);
  const named = useStore((state) => namingKey(state.me.profile), app.store);
  const links = useMemo(() => ({ ...navigation, named }), [navigation, named]);
  return <NavigationContext.Provider value={links}>{children}</NavigationContext.Provider>;
}
