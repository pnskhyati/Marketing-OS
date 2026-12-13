import React, { useCallback, useEffect, useState } from 'react';
import CampaignsView from './CampaignsView';
import type { Campaign, NavCategory, SubCategory } from '../../types';
import type { CampaignFormData } from '../../data/campaignBlueprintGenerator';
import { getCompanyProfile } from '../../legacy/services/companyService';
import { campaignsApi } from '../../legacy/services/workspaceRecordsService';

interface LiveCampaignsProps {
  activeSubCategory: SubCategory;
  onNavigate: (category: NavCategory, subCategory?: SubCategory) => void;
  onNotify?: (title: string, desc: string) => void;
}

export default function LiveCampaigns({ activeSubCategory, onNavigate, onNotify }: LiveCampaignsProps) {
  // Campaigns live on the server for this workspace. Nothing is kept in browser storage.
  const [campaigns, setCampaigns] = useState<Campaign[]>([]);
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [loadError, setLoadError] = useState('');
  const [companyName, setCompanyName] = useState('');
  const [formPatch, setFormPatch] = useState<Partial<CampaignFormData>>();

  const loadCampaigns = useCallback(async () => {
    setLoadState('loading');
    try {
      setCampaigns(await campaignsApi.list());
      setLoadState('ready');
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Could not load campaigns');
      setLoadState('error');
    }
  }, []);

  useEffect(() => {
    void loadCampaigns();
  }, [loadCampaigns]);

  /** Run a server call; on failure tell the user and re-throw so the screen does not pretend it worked. */
  const persist = async <T,>(failTitle: string, call: () => Promise<T>): Promise<T> => {
    try {
      return await call();
    } catch (err) {
      onNotify?.(failTitle, err instanceof Error ? err.message : 'The server did not save the change.');
      throw err;
    }
  };

  useEffect(() => {
    void getCompanyProfile()
      .then((p) => {
        if (!p) return;
        setCompanyName(p.companyName || '');
        setFormPatch({
          name: p.companyName ? `${p.companyName} growth` : undefined,
          industry: p.industry || undefined,
          audienceDescription: p.audience || undefined,
          brandVoice: p.voiceTone?.slice(0, 40) || undefined,
          description: [p.tagline, p.productsFocus].filter(Boolean).join(' — ') || undefined,
          additionalInstructions: [
            p.writingStyle,
            p.extraGuidelines,
            (p.avoid || []).length ? `Avoid: ${(p.avoid || []).join(', ')}` : '',
          ]
            .filter(Boolean)
            .join('\n'),
        });
      })
      .catch(() => undefined);
  }, []);

  if (loadState === 'loading') {
    return <div className="py-16 text-center text-sm text-[#A9BFA5]" role="status">Loading campaigns…</div>;
  }
  if (loadState === 'error') {
    return (
      <div className="py-16 text-center space-y-3" role="alert">
        <p className="text-sm text-rose-400">Could not load your campaigns: {loadError}</p>
        <button type="button" onClick={() => void loadCampaigns()} className="border border-[rgba(169,191,165,0.3)] px-4 py-2 text-xs font-mono uppercase tracking-wider text-[#E8E9D8] cursor-pointer">
          Try again
        </button>
      </div>
    );
  }

  return (
    <CampaignsView
      campaigns={campaigns}
      activeSubCategory={activeSubCategory}
      companyName={companyName}
      initialFormPatch={formPatch}
      onAddCampaign={async (camp) => {
        const saved = await persist('Campaign not saved', () => campaignsApi.create(camp));
        setCampaigns((prev) => [saved, ...prev]);
        onNotify?.('Campaign created', `"${saved.name}" saved to your workspace.`);
        return saved;
      }}
      onUpdateCampaign={async (updated) => {
        const saved = await persist('Campaign not updated', () => campaignsApi.update(updated));
        setCampaigns((prev) => prev.map((c) => (c.id === saved.id ? saved : c)));
        onNotify?.('Campaign updated', `"${saved.name}" saved.`);
        return saved;
      }}
      onDeleteCampaign={async (id) => {
        await persist('Campaign not deleted', () => campaignsApi.remove(id));
        setCampaigns((prev) => prev.filter((c) => c.id !== id));
        onNotify?.('Campaign deleted', 'The campaign was removed from your workspace.');
      }}
      onNavigateToModule={(cat, sub) => onNavigate(cat as NavCategory, (sub as SubCategory) || undefined)}
      isFirstRun={campaigns.length === 0}
    />
  );
}
