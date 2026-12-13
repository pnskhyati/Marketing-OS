import React, { useCallback, useEffect, useState } from 'react';
import CreativeLabView, { type CreativeLiveGenerateFn } from './CreativeLabView';
import { buildHeroImagePrompt, composeAdImagePrompt } from './creative/visualBriefBuilder';
import {
  buildInstagramCarouselPrompts,
  isInstagramCarouselContent,
  isInstagramPlatform,
} from './creative/instagramCarousel';
import {
  formatTopicSocialPackForSchedule,
  mapTopicSocialToVariation,
} from './creative/socialPostFormat';
import SocialHubView from './SocialHubView';
import type { GeneratedAsset, ScheduledPost, SocialAccount, SubCategory } from '../../types';
import type { GeneratedVariation } from './creative/OutputWorkspace';
import type { BrandContext } from './creative/BrandContextBanner';
import {
  generateContentIdeas,
  generateImage,
  generateTopicSocialPack,
  type TopicSocialPost,
} from '../../legacy/services/geminiService';
import { generatePostsText } from '../../legacy/linkedin/geminiService';
import { getCompanyProfile } from '../../legacy/services/companyService';
import { getInstagramStatus } from '../../legacy/services/instagramService';
import { getFacebookStatus } from '../../legacy/services/facebookService';
import { contentAssetsApi, scheduledPostsApi } from '../../legacy/services/workspaceRecordsService';

/** Inline images above this size are kept out of the saved record (the request would be rejected). */
const MAX_PERSISTED_IMAGE_CHARS = 1_400_000;

interface LiveContentProps {
  activeSubCategory: SubCategory;
  onNavigateSub: (sub: SubCategory) => void;
  onNotify?: (title: string, desc: string) => void;
  onOpenLinkedInStudio?: () => void;
  onOpenConnections?: () => void;
}

function resolveSocialPlatforms(channel: string): string[] {
  if (!channel || channel.includes('All platforms')) {
    return ['LinkedIn', 'Facebook', 'Instagram', 'X (Twitter)'];
  }
  if (channel.includes('Instagram')) return ['Instagram'];
  if (channel.includes('LinkedIn')) return ['LinkedIn'];
  if (channel.includes('Facebook')) return ['Facebook'];
  if (channel.includes('Twitter') || channel === 'X (Twitter)') return ['X (Twitter)'];
  if (channel.includes('Substack')) return ['Substack Notes'];
  return [channel];
}


async function fetchLinkedInConnected(): Promise<boolean> {
  try {
    const res = await fetch('/api/auth/status', { credentials: 'include' });
    if (!res.ok) return false;
    const json = await res.json();
    return Boolean(json.authenticated || json.data?.authenticated || json.user);
  } catch {
    return false;
  }
}

export default function LiveContent({
  activeSubCategory,
  onNavigateSub,
  onNotify,
  onOpenLinkedInStudio,
  onOpenConnections,
}: LiveContentProps) {
  // Content lives on the server for this workspace. Nothing is kept in browser storage.
  const [assets, setAssets] = useState<GeneratedAsset[]>([]);
  const [scheduledPosts, setScheduledPosts] = useState<ScheduledPost[]>([]);
  const [loadState, setLoadState] = useState<'loading' | 'ready' | 'error'>('loading');
  const [loadError, setLoadError] = useState('');
  const [brandContext, setBrandContext] = useState<BrandContext | undefined>();
  const [accounts, setAccounts] = useState<SocialAccount[]>([]);

  const loadContent = useCallback(async () => {
    setLoadState('loading');
    try {
      const [a, p] = await Promise.all([contentAssetsApi.list(), scheduledPostsApi.list()]);
      setAssets(a);
      setScheduledPosts(p);
      setLoadState('ready');
    } catch (err) {
      setLoadError(err instanceof Error ? err.message : 'Could not load your content');
      setLoadState('error');
    }
  }, []);

  useEffect(() => {
    void loadContent();
  }, [loadContent]);

  /** Run a server call; tell the user if it failed and report whether it worked. Never throws. */
  const tryPersist = async <T,>(failTitle: string, call: () => Promise<T>): Promise<{ ok: true; value: T } | { ok: false }> => {
    try {
      return { ok: true, value: await call() };
    } catch (err) {
      onNotify?.(failTitle, err instanceof Error ? err.message : 'The server did not save the change.');
      return { ok: false };
    }
  };

  const saveAsset = async (asset: GeneratedAsset) => {
    const imageTooBig = Boolean(asset.imageUrl && asset.imageUrl.length > MAX_PERSISTED_IMAGE_CHARS);
    const payload: GeneratedAsset = imageTooBig ? { ...asset, imageUrl: undefined } : asset;
    const result = await tryPersist('Asset not saved', () => contentAssetsApi.create(payload));
    if (!result.ok) return;
    setAssets((prev) => [result.value, ...prev]);
    onNotify?.(
      'Asset saved',
      imageTooBig
        ? `"${result.value.title}" saved to your content library. The image was too large to store, so only the text was kept.`
        : `"${result.value.title}" added to your content library.`
    );
  };

  useEffect(() => {
    void getCompanyProfile()
      .then((profile) => {
        if (!profile) return;
        setBrandContext({
          productName: profile.companyName || 'Nexora',
          brandVoice: profile.voiceTone || 'Clear · Confident · Helpful',
          audience: profile.audience || 'Growth and marketing teams',
          visualLanguage: profile.writingStyle?.slice(0, 80) || 'Minimal · Clean · On-brand',
          brandConstraints: (profile.avoid || []).join(', ') || 'No invented pricing or medical claims',
        });
      })
      .catch(() => undefined);

    void Promise.all([
      getInstagramStatus().catch(() => null),
      getFacebookStatus().catch(() => null),
      fetchLinkedInConnected(),
    ]).then(([ig, fb, li]) => {
      setAccounts([
        {
          id: 'acc-li',
          platform: 'LinkedIn',
          handle: li ? 'Connected workspace' : 'Not connected',
          status: li ? 'Connected' : 'Disconnected',
          followers: '—',
          engagement: '—',
          lastSync: li ? 'Live' : 'Open LinkedIn studio',
        },
        {
          id: 'acc-ig',
          platform: 'Instagram',
          handle: ig?.account?.username ? `@${ig.account.username}` : 'Not connected',
          status: ig?.connected ? 'Connected' : 'Disconnected',
          followers: '—',
          engagement: '—',
          lastSync: ig?.connected ? 'Live' : 'Channels tab',
        },
        {
          id: 'acc-fb',
          platform: 'Meta',
          handle: fb?.account?.pageName || 'Not connected',
          status: fb?.connected ? 'Connected' : 'Disconnected',
          followers: '—',
          engagement: '—',
          lastSync: fb?.connected ? 'Live' : 'Channels tab',
        },
      ]);
    });
  }, []);

  const attachGeneratedImages = useCallback(
    async (
      variations: GeneratedVariation[],
      opts: {
        topic: string;
        brand: BrandContext;
        formPrompt?: string;
        visualImageMode?: 'per-platform' | 'shared';
        visualDirection?: string;
      }
    ) => {
      if (!variations.length) return variations;

      const sharedMode = opts.visualImageMode === 'shared';

      if (sharedMode) {
        const seedDirection =
          opts.visualDirection?.trim() ||
          variations.map((v) => v.imagePrompt).find(Boolean) ||
          '';
        const sharedPrompt = composeAdImagePrompt({
          topic: opts.topic,
          product: opts.brand.productName,
          audience: opts.brand.audience,
          aiVisualDirection: seedDirection,
          formPrompt: opts.formPrompt,
        });
        try {
          const sharedUrl = await generateImage(sharedPrompt);
          for (const v of variations) {
            v.imagePrompt = sharedPrompt;
            v.imageUrl = sharedUrl;
            v.imageUrls = undefined;
            v.carouselImagePrompts = undefined;
            v.sharedCampaignImage = true;
          }
        } catch {
          /* text-only; user can render manually */
        }
        return variations;
      }

      for (const v of variations) {
        const platform = v.platform || v.versionLabel || '';
        const isIg = isInstagramPlatform(platform);
        const carouselPrompts = buildInstagramCarouselPrompts(v.content || '', {
          topic: opts.topic,
          product: opts.brand.productName,
          audience: opts.brand.audience,
          aiVisualDirection: v.imagePrompt,
          fromModel: v.carouselImagePrompts,
        });

        if (isIg && carouselPrompts.length >= 2) {
          v.carouselImagePrompts = carouselPrompts;
          const urls: string[] = [];
          for (let c = 0; c < carouselPrompts.length; c++) {
            try {
              const url = await generateImage(carouselPrompts[c]!);
              urls.push(url);
            } catch {
              /* skip failed frame; user can Regenerate per slide */
            }
          }
          if (urls.length) {
            v.imageUrls = urls;
            v.imageUrl = urls[0];
            v.imagePrompt = v.carouselImagePrompts[0];
          }
          continue;
        }

        v.imagePrompt = composeAdImagePrompt({
          topic: opts.topic,
          product: opts.brand.productName,
          audience: opts.brand.audience,
          aiVisualDirection: v.imagePrompt,
          formPrompt: opts.formPrompt,
        });
        if (isIg && isInstagramCarouselContent(v.content || '')) {
          v.imagePrompt = v.imagePrompt.replace(
            'Aspect ratio 16:9 landscape',
            'Aspect ratio 4:5 vertical portrait'
          );
        }

        try {
          v.imageUrl = await generateImage(v.imagePrompt);
        } catch {
          /* keep text; user can Regenerate image per tab */
        }
      }

      return variations;
    },
    []
  );

  const liveGenerate: CreativeLiveGenerateFn = useCallback(async ({ category, count, customPrompt, brandContext: brand, formsState }) => {
    const social = formsState.socialForm;
    const topicFromForm = [social.coreHook, social.keyTakeaways].filter(Boolean).join('\n').trim();
    const topic = (customPrompt || topicFromForm || '').trim();
    const visualImageMode = social.visualImageMode ?? 'per-platform';
    const imageOptsBase = {
      brand,
      visualImageMode,
      visualDirection: social.visualDirection,
    };

    if (category === 'Hero Brief' || category === 'Product Render' || category === 'Brand Specimen') {
      const b = formsState.heroBriefForm;
      const visualTopic = [customPrompt, b.focalSubject, b.aesthetic].filter(Boolean).join('. ').trim();
      const platforms = resolveSocialPlatforms(social.platform || 'All platforms (multi-channel pack)');
      const formPrompt = buildHeroImagePrompt(formsState);

      const pack = await generateTopicSocialPack({
        topic: visualTopic || `${category} for ${brand.productName}`,
        product: brand.productName,
        audience: brand.audience,
        platforms,
        postCount: Math.min(platforms.length, Math.max(1, count)),
        voiceMode: 'custom',
        customTone: brand.brandVoice,
        formatHint: social.format || 'Paid social / feed post with hero visual',
      });

      const posts = pack.posts?.length ? pack.posts : [];
      if (posts.length) {
        const mapped = posts.map((post, i) =>
          mapTopicSocialToVariation(post, pack, i, {
            imagePrompt: post.imagePrompt || formPrompt,
          })
        );
        return attachGeneratedImages(mapped, {
          ...imageOptsBase,
          topic: visualTopic || topic,
          formPrompt,
        });
      }
      throw new Error('Vertex returned no posts for this visual brief. Try a clearer prompt or check /api/ai/status.');
    }

    if (category === 'Social Post' && topic) {
      const platforms = resolveSocialPlatforms(social.platform);
      const multiChannel = platforms.length > 1;

      const pack = await generateTopicSocialPack({
        topic,
        product: brand.productName,
        audience: brand.audience,
        platforms,
        postCount: multiChannel ? platforms.length : Math.max(1, count),
        voiceMode: 'custom',
        customTone: brand.brandVoice,
        formatHint: social.format,
      });

      const posts = pack.posts?.length
        ? pack.posts
        : [];

      if (posts.length) {
        const mapped = posts.map((post, i) => mapTopicSocialToVariation(post, pack, i));
        return attachGeneratedImages(mapped, { ...imageOptsBase, topic });
      }
      throw new Error('Vertex returned no posts for this topic. Try a clearer prompt or check /api/ai/status.');
    }

    const platform =
      category === 'Social Post'
        ? social.platform
        : category === 'Email Copy'
          ? 'Email'
          : 'LinkedIn';

    const ideas = await generateContentIdeas({
      product: brand.productName,
      goal: customPrompt || topic || `${category} for ${brand.audience}`,
      audience: brand.audience,
      platform,
      tone: brand.brandVoice,
      voiceMode: 'custom',
      customTone: brand.brandVoice,
    });

    const captions = ideas.captions?.length ? ideas.captions : [ideas.videoScript || 'Generated draft'];
    const prompts = ideas.imagePrompts || [];
    const list: GeneratedVariation[] = [];

    for (let i = 0; i < Math.max(1, count); i++) {
      const caption = captions[i % captions.length];
      const imagePrompt = prompts[i % Math.max(prompts.length, 1)] || social.visualDirection;
      list.push({
        id: `live-${Date.now()}-${i}`,
        versionLabel: `${category} ${i + 1}`,
        content: String(caption || '').trim(),
        imagePrompt,
      });
    }
    return list;
  }, [attachGeneratedImages]);

  const liveGenerateDraft = useCallback(async (prompt: string, platforms: string[]) => {
    const topic = prompt.trim();
    if (topic) {
      const mapped = platforms.map((p) => {
        const lower = p.toLowerCase();
        if (lower.includes('instagram')) return 'Instagram';
        if (lower.includes('facebook') || lower.includes('meta')) return 'Facebook';
        if (lower.includes('twitter') || lower === 'x') return 'X (Twitter)';
        if (lower.includes('linkedin')) return 'LinkedIn';
        return p;
      });
      const channelPlatforms =
        mapped.length > 1 ? mapped : resolveSocialPlatforms('All platforms (multi-channel pack)');

      try {
        const pack = await generateTopicSocialPack({
          topic,
          product: brandContext?.productName || 'Nexora',
          audience: brandContext?.audience || 'target buyers',
          platforms: channelPlatforms.length > 1 ? channelPlatforms : mapped,
          postCount: channelPlatforms.length > 1 ? channelPlatforms.length : 1,
          voiceMode: 'custom',
          customTone: brandContext?.brandVoice || 'professional',
        });
        if (pack.posts?.length) {
          return formatTopicSocialPackForSchedule(pack.posts, pack, mapped);
        }
      } catch (packErr) {
        const msg = packErr instanceof Error ? packErr.message : String(packErr);
        throw new Error(msg || 'Vertex topic generation failed');
      }
    }

    const primary = platforms[0] || 'LinkedIn';
    if (primary.toLowerCase().includes('linkedin')) {
      const posts = await generatePostsText(
        'ai-guided',
        { brief: prompt },
        {
          postType: 'Thought Leadership',
          tone: 'Professional',
          length: 'Medium',
          useEmojis: false,
          includeCTA: true,
          voiceMode: 'company',
        },
        1
      );
      const first = posts[0];
      if (first) {
        return [first.headline, first.content].filter(Boolean).join('\n\n');
      }
      throw new Error('Vertex returned no LinkedIn post. Check /api/ai/status and GCP billing.');
    }

    const ideas = await generateContentIdeas({
      product: brandContext?.productName || 'Nexora',
      goal: prompt,
      audience: brandContext?.audience || 'target buyers',
      platform: primary,
      tone: brandContext?.brandVoice || 'professional',
      voiceMode: 'custom',
      customTone: brandContext?.brandVoice || 'professional',
    });
    return (ideas.captions?.[0] || ideas.videoScript || prompt).trim();
  }, [brandContext]);

  const isSchedule =
    activeSubCategory === 'schedule' ||
    activeSubCategory === 'social-posts' ||
    activeSubCategory === 'manual-scheduling' ||
    activeSubCategory === 'connect' ||
    activeSubCategory === 'ai-guided-creation';

  const isLibrary =
    activeSubCategory === 'library' ||
    activeSubCategory === 'content-library' ||
    activeSubCategory === 'generated-assets';

  if (loadState === 'loading') {
    return <div className="py-16 text-center text-sm text-[#A9BFA5]" role="status">Loading your content…</div>;
  }
  if (loadState === 'error') {
    return (
      <div className="py-16 text-center space-y-3" role="alert">
        <p className="text-sm text-rose-400">Could not load your content: {loadError}</p>
        <button type="button" onClick={() => void loadContent()} className="border border-[rgba(169,191,165,0.3)] px-4 py-2 text-xs font-mono uppercase tracking-wider text-[#E8E9D8] cursor-pointer">
          Try again
        </button>
      </div>
    );
  }

  if (isSchedule) {
    return (
      <SocialHubView
        activeSubCategory={
          activeSubCategory === 'schedule' || activeSubCategory === 'social-posts'
            ? 'ai-guided-creation'
            : activeSubCategory
        }
        accounts={accounts}
        scheduledPosts={scheduledPosts}
        onNavigateSub={onNavigateSub}
        onSchedulePostSuccess={() => onNotify?.('Post saved', 'Saved to your schedule queue. Nothing was published.')}
        onAddScheduledPost={async (post) => {
          const r = await tryPersist('Post not saved', () => scheduledPostsApi.create(post));
          if (r.ok) setScheduledPosts((prev) => [r.value, ...prev]);
          return r.ok;
        }}
        onDeleteScheduledPost={async (id) => {
          const r = await tryPersist('Post not deleted', () => scheduledPostsApi.remove(id));
          if (r.ok) {
            setScheduledPosts((prev) => prev.filter((p) => p.id !== id));
            onNotify?.('Post removed', 'The post was removed from your queue.');
          }
          return r.ok;
        }}
        onUpdateScheduledPost={async (updated) => {
          const r = await tryPersist('Post not updated', () => scheduledPostsApi.update(updated));
          if (r.ok) setScheduledPosts((prev) => prev.map((p) => (p.id === r.value.id ? r.value : p)));
          return r.ok;
        }}
        isFirstRun={scheduledPosts.length === 0 && accounts.every((a) => a.status !== 'Connected')}
        liveGenerateDraft={liveGenerateDraft}
        onOpenLinkedInStudio={onOpenLinkedInStudio}
        onOpenConnections={onOpenConnections}
      />
    );
  }

  return (
    <CreativeLabView
      activeSubCategory={isLibrary ? 'generated-assets' : 'create'}
      assets={assets}
      onNavigateSub={onNavigateSub}
      onGenerateSuccess={(asset) => void saveAsset(asset)}
      onUpdateAsset={async (asset) => {
        const r = await tryPersist('Asset not updated', () => contentAssetsApi.update(asset));
        if (r.ok) {
          setAssets((prev) => prev.map((a) => (a.id === r.value.id ? r.value : a)));
          onNotify?.('Asset updated', `"${r.value.title}" saved.`);
        }
        return r.ok;
      }}
      onDeleteAsset={async (id) => {
        const r = await tryPersist('Asset not deleted', () => contentAssetsApi.remove(id));
        if (r.ok) {
          setAssets((prev) => prev.filter((a) => a.id !== id));
          onNotify?.('Asset deleted', 'The asset was removed from your content library.');
        }
        return r.ok;
      }}
      liveGenerate={liveGenerate}
      liveRenderImage={generateImage}
      initialBrandContext={brandContext}
    />
  );
}
