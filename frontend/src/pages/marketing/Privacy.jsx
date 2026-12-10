import LegalPage from './LegalPage.jsx'
import Seo from '../../components/Seo.jsx'
import { COMPANY, SITE } from '../../config/site'

const SECTIONS = [
  {
    heading: '1. Introduction',
    body: [
      `${SITE.name} is a software product developed and operated by ${COMPANY.legalName} ("Wyndcore Technologies", "we", "us", or "our"). This Privacy Policy explains how we collect, use, share, and protect your information when you use the ${SITE.name} website and application (the "Service").`,
      `For the purposes of this policy, ${COMPANY.legalName} is the company responsible for operating the Service and for the handling of information in connection with the Service, as described in this policy.`,
      'By creating an account or using the Service, you agree to the practices described in this policy. If you do not agree, please do not use the Service.',
    ],
  },
  {
    heading: '2. Information We Collect',
    body: [
      'Account information: your name, email address, and password (stored in hashed form) when you register.',
      'Business profile: details you provide during onboarding — such as your business name, industry, target audience, brand voice, goals, and website — which we use to personalize AI-generated content.',
      'Content and AI prompts: the prompts you enter, the content you create or import, and the posts, captions, images, and carousels the Service generates or that you schedule and publish.',
      'Connected social accounts: when you connect a platform, we store the access tokens and basic account details needed to publish on your behalf.',
      'Usage and device data: technical information such as browser type, device, and interactions with the Service, collected to keep it secure and improve it.',
    ],
  },
  {
    heading: '3. How We Use Your Information',
    body: [
      'We use your information to provide, operate, and improve the Service; generate content personalized to your business profile; publish to your connected accounts when you instruct us to; provide support; secure our systems and prevent abuse; and communicate with you about your account and important changes.',
      'We do not sell your personal information.',
    ],
  },
  {
    heading: '4. AI Prompts and Generated Content',
    body: [
      'Your prompts and the content you generate are processed to deliver results and may be handled by third-party AI providers strictly to perform that processing. We do not use your private prompts or generated content to train our own models without your consent.',
      'You are responsible for reviewing AI-generated content before publishing it. Generated output may be inaccurate or require editing.',
    ],
  },
  {
    heading: '5. Connected Social Media Accounts',
    body: [
      'When you connect a social platform, you authorize us to access the permissions you grant (for example, publishing content). We store only the tokens and metadata needed to provide the Service.',
      'Access and refresh tokens are encrypted at rest, are never returned by our API, and are never shown in your browser.',
      'You can disconnect any account at any time from your Social Accounts page. Disconnecting deletes that platform\'s stored tokens and account details from our database immediately and revokes our access going forward. The rest of your account is unaffected.',
    ],
  },
  {
    heading: '6. Cookies and Analytics',
    body: [
      'We use essential cookies to keep you signed in and remember your preferences. With your consent where required, we may use privacy-respecting analytics to understand how the Service is used so we can improve it. You can control cookies through your browser settings.',
    ],
  },
  {
    heading: '7. How We Share Information',
    body: [
      'We share information only with service providers who help us operate the Service (such as hosting, AI processing, and payment processing), and only to the extent needed to perform their work under confidentiality obligations.',
      'We may disclose information if required by law, to protect our rights and users, or in connection with a merger or acquisition. We do not sell your data to advertisers.',
    ],
  },
  {
    heading: '8. Data Retention',
    body: [
      'We retain your information for as long as your account is active or as needed to provide the Service.',
      'You can permanently delete your account at any time from Settings, under Danger Zone. This is immediate and irreversible: your profile, posts, plans, campaigns, uploaded images and every connected social account — including its stored access tokens — are removed from our live systems as part of the request. Residual copies may remain in our hosting provider\'s encrypted database backups for a short retention period, after which those backups are overwritten.',
      'If you cannot sign in, you can ask us to delete your account by email. Full instructions, including what we store and what happens after a request, are on our Data Deletion page at /data-deletion.',
    ],
  },
  {
    heading: '9. Data Security',
    body: [
      'We use industry-standard measures to protect your data in transit and at rest, including encryption and access controls. No method of transmission or storage is completely secure, but we work continuously to safeguard your information.',
    ],
  },
  {
    heading: '10. Your Rights and Choices',
    body: [
      'Depending on your location, you may have the right to access, correct, export, or delete your personal data, and to object to or restrict certain processing. You can manage most of your information directly in your settings, and delete your account and all of its data yourself — see /data-deletion.',
      `To exercise any right or ask a question, contact us at ${SITE.supportEmail}.`,
    ],
  },
  {
    heading: '11. International Data Transfers',
    body: [
      'Your information may be processed in countries other than your own. Where we transfer data internationally, we take steps to ensure it receives an adequate level of protection consistent with this policy.',
    ],
  },
  {
    heading: '12. Children\'s Privacy',
    body: [
      'The Service is not intended for anyone under the age of 16, and we do not knowingly collect personal information from children. If you believe a child has provided us data, please contact us and we will remove it.',
    ],
  },
  {
    heading: '13. Changes to This Policy',
    body: [
      'We may update this Privacy Policy from time to time. Material changes will be communicated through the app or by email, and the "Last updated" date above will reflect the latest revision.',
    ],
  },
  {
    heading: '14. Contact Us',
    body: [
      `${COMPANY.legalName} operates ${SITE.name}.`,
      `Official company website: ${COMPANY.website}`,
      `Questions about this policy or your data? Contact us at ${SITE.supportEmail} or ${SITE.supportPhone}.`,
    ],
  },
]

export default function Privacy() {
  return (
    <>
      <Seo />
      <LegalPage title="Privacy Policy" updated="August 16, 2026" sections={SECTIONS} />
    </>
  )
}
