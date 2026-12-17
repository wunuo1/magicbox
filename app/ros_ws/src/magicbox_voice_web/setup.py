from setuptools import setup

package_name = 'magicbox_voice_web'

setup(
    name=package_name,
    version='0.1.0',
    packages=[package_name],
    data_files=[
        ('share/ament_index/resource_index/packages', ['resource/' + package_name]),
        ('share/' + package_name, ['package.xml']),
        ('share/' + package_name + '/launch', ['launch/voice_web.launch.py']),
        ('share/' + package_name + '/web', ['magicbox_voice_web/web/index.html']),
    ],
    install_requires=['setuptools'],
    zip_safe=True,
    maintainer='magicbox',
    maintainer_email='magicbox@d-robotics.cc',
    description='语音对话可视化页面 + 云端大模型节点',
    license='Apache-2.0',
    tests_require=['pytest'],
    entry_points={
        'console_scripts': [
            'voice_web_node = magicbox_voice_web.voice_web_node:main',
            'voice_cloud_node = magicbox_voice_web.voice_cloud_node:main',
        ],
    },
)
